"""Bring your own model: custom endpoints, SSRF guard, JSON repair, per-project LLM, qualification, migration."""

import ipaddress
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

if "DATABASE_URL" not in os.environ:  # running this module alone: same isolated setup as test_api.py
    _tmp = tempfile.mkdtemp()
    os.environ.update({"DATABASE_URL": f"sqlite:///{_tmp}/test.db", "SPECTRACT_DATA_DIR": _tmp,
                       "SPECTRACT_LLM_PROVIDER": "none", "SPECTRACT_GITHUB_POLL_SECONDS": "0",
                       "SPECTRACT_ENV_FILE": "/dev/null", "SPECTRACT_SIGNUP_CODE": "invite-123"})

from fastapi.testclient import TestClient

from spectract.api import app
from spectract.checks.llm_checks import FINDINGS_SCHEMA
from spectract.db import MergeRequestRow, RepoRow, session
from spectract.llm import netguard
from spectract.llm.base import InvalidOutput, LLMClient, build_client, get_llm_for_project
from spectract.llm.netguard import ALLOW_PRIVATE_ENV, UnsafeURL, blocked_reason, check_url
from spectract.llm.openrouter_client import OpenAICompatibleClient, clean_headers, normalize_base_url

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "dataset" / "generated"
OK_SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}


def _fake_dns(monkeypatch, table: dict[str, list[str]]):
    real = socket.getaddrinfo

    def fake(host, port, *args, **kwargs):
        if host in table:
            return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port))
                    for a in table[host]]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(netguard.socket, "getaddrinfo", fake)


# ------------------------------------------------------------------ URL normalisation
@pytest.mark.parametrize("raw, expected", [
    ("http://gpu-box:8000/v1", "http://gpu-box:8000/v1/chat/completions"),
    ("http://gpu-box:8000/v1/", "http://gpu-box:8000/v1/chat/completions"),
    ("http://gpu-box:8000/v1/chat/completions", "http://gpu-box:8000/v1/chat/completions"),
    ("  HTTPS://llm.example.com/openai/v1/chat/completions/ ", "https://llm.example.com/openai/v1/chat/completions"),
    ("http://localhost:11434", "http://localhost:11434/v1/chat/completions"),
    ("https://gw.example.com/openai/deployments/gpt4o/chat/completions?api-version=2024-10-21",
     "https://gw.example.com/openai/deployments/gpt4o/chat/completions?api-version=2024-10-21"),
    ("https://gw.example.com/openai/deployments/gpt4o?api-version=2024-10-21",
     "https://gw.example.com/openai/deployments/gpt4o/chat/completions?api-version=2024-10-21"),
    ("http://[::1]:8080/v1", "http://[::1]:8080/v1/chat/completions"),
])
def test_base_url_normalisation(raw, expected):
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize("raw", ["", "ftp://host/v1", "file:///etc/passwd", "gpu-box:8000/v1", "http:///v1",
                                 "http://user:pw@host/v1", "http://host/v1#x", "http://host:99999/v1",
                                 "http://host/v1/completions"])
def test_bad_base_urls_are_rejected(raw):
    with pytest.raises(ValueError):
        normalize_base_url(raw)


def test_extra_headers_are_validated():
    assert clean_headers({"api-key": " abc ", "X-Org": "7", "": "ignored"}) == {"api-key": "abc", "X-Org": "7"}
    for bad in ({"Host": "x"}, {"bad header": "x"}, {"X-A": "a\r\nInjected: 1"}, {f"X-{i}": "v" for i in range(11)}):
        with pytest.raises(ValueError):
            clean_headers(bad)


# ------------------------------------------------------------------ SSRF guard
@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "169.254.1.1", "100.64.0.1", "0.0.0.0",
    "224.0.0.1", "240.0.0.1", "::1", "fd00::1", "fd12:3456::1", "fe80::1", "fec0::1", "::", "ff02::1",
    "::ffff:127.0.0.1", "::ffff:169.254.169.254", "64:ff9b::a9fe:a9fe", "2002:7f00:1::", "fd00:ec2::254",
])
def test_non_public_addresses_are_blocked(address):
    assert blocked_reason(ipaddress.ip_address(address), allow_private=False)


def test_public_addresses_pass_and_private_needs_the_flag(monkeypatch):
    for address in ("8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"):
        assert blocked_reason(ipaddress.ip_address(address), allow_private=False) is None
    monkeypatch.setenv(ALLOW_PRIVATE_ENV, "true")
    for address in ("127.0.0.1", "10.0.0.5", "::1", "fd00::1", "fe80::1"):
        assert blocked_reason(ipaddress.ip_address(address)) is None
    # metadata, multicast and unspecified stay blocked even on-prem
    for address in ("169.254.169.254", "fd00:ec2::254", "::ffff:169.254.169.254", "224.0.0.1", "0.0.0.0"):
        assert blocked_reason(ipaddress.ip_address(address))
    monkeypatch.setenv(ALLOW_PRIVATE_ENV, "false")
    assert blocked_reason(ipaddress.ip_address("10.0.0.5"))


def test_hostname_resolving_to_a_private_address_is_rejected(monkeypatch):
    monkeypatch.delenv(ALLOW_PRIVATE_ENV, raising=False)
    _fake_dns(monkeypatch, {"innocent.example": ["10.0.0.7"], "v6.example": ["fd00::7"],
                            "mixed.example": ["93.184.216.34", "127.0.0.1"], "public.example": ["93.184.216.34"]})
    for url in ("http://innocent.example/v1/chat/completions", "https://v6.example/v1/chat/completions",
                "https://mixed.example/v1/chat/completions", "http://127.0.0.1:8000/v1/chat/completions",
                "http://[::1]:8000/v1/chat/completions", "http://169.254.169.254/latest/meta-data",
                "http://[fd00::1]/v1/chat/completions"):
        with pytest.raises(UnsafeURL):
            check_url(url)
    check_url("https://public.example/v1/chat/completions")
    with pytest.raises(UnsafeURL):
        check_url("gopher://public.example/")
    # building a custom client checks too
    with pytest.raises(UnsafeURL):
        build_client("custom", None, "m", "m", base_url="http://innocent.example/v1")
    monkeypatch.setenv(ALLOW_PRIVATE_ENV, "true")
    check_url("http://innocent.example/v1/chat/completions")
    with pytest.raises(UnsafeURL):
        check_url("http://169.254.169.254/v1/chat/completions")


def test_every_request_is_rechecked_and_pinned(monkeypatch):
    """DNS rebinding: the name is resolved and checked again per request, and the connection goes to that address."""
    monkeypatch.delenv(ALLOW_PRIVATE_ENV, raising=False)
    table = {"rebind.example": ["93.184.216.34"]}
    _fake_dns(monkeypatch, table)
    sent = []

    def fake_send(self, request):
        sent.append((str(request.url), request.headers.get("host"), request.extensions.get("sni_hostname")))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]}, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fake_send)
    client = build_client("custom", "sk-x", "m", "m", base_url="https://rebind.example/v1")
    assert client.http.follow_redirects is False
    assert client.structured("s", "u", OK_SCHEMA) == {"ok": True}
    assert sent[-1] == ("https://93.184.216.34/v1/chat/completions", "rebind.example", "rebind.example")
    table["rebind.example"] = ["127.0.0.1"]  # the answer changes after the URL was accepted
    with pytest.raises(UnsafeURL):
        client.structured("s", "u", OK_SCHEMA)
    assert len(sent) == 1


def test_redirects_are_not_followed():
    def handler(request):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/"})

    c = OpenAICompatibleClient("custom", "", "m", "m", base_url="https://llm.example.com/v1")
    c.http = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match="redirect"):
        c.structured("s", "u", OK_SCHEMA)


# ------------------------------------------------------------------ JSON modes and the repair retry
def _mock_client(handler, json_mode="json_object", headers=None):
    c = OpenAICompatibleClient("custom", "sk-local", "m", "m", base_url="https://llm.example.com/v1",
                               json_mode=json_mode, extra_headers=headers)
    c.http = httpx.Client(transport=httpx.MockTransport(handler), headers=c.http.headers)
    return c


def _reply(content: str, usage: dict | None = None) -> httpx.Response:
    body = {"choices": [{"message": {"content": content}}]}
    if usage:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def test_invalid_json_is_repaired_once_with_the_error():
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return _reply("Sure! Here are the findings: none.", {"prompt_tokens": 10, "completion_tokens": 5})
        return _reply('```json\n{"findings": []}\n```', {"prompt_tokens": 12, "completion_tokens": 4})

    records = []
    c = _mock_client(handler, headers={"X-Gateway-Key": "g-1"})
    c.recorder = records.append
    assert c.structured("sys", "review this", FINDINGS_SCHEMA, purpose="llm_doc_review") == {"findings": []}
    assert len(seen) == 2
    repair = seen[1]["messages"][1]["content"]
    assert repair.startswith("review this") and "could not be used" in repair and "no JSON object" in repair
    assert records == [{**records[0], "first_try_ok": False, "repaired": True, "ok": True, "invalid_output": True,
                        "prompt_tokens": 22, "completion_tokens": 9}]


def test_schema_violation_is_repaired_with_the_validation_error():
    seen = []
    bad = {"findings": [{"artifact": "code", "question": "business_fit", "severity": "critical", "message": "m",
                         "quote": "q", "requirement_ids": []}]}

    def handler(request):
        seen.append(json.loads(request.content))
        return _reply(json.dumps(bad) if len(seen) == 1 else '{"findings": []}')

    assert _mock_client(handler).structured("s", "u", FINDINGS_SCHEMA) == {"findings": []}
    assert "'critical' not in enum" in seen[1]["messages"][1]["content"]


def test_second_invalid_answer_fails_and_the_check_does_not_run():
    """After one failed repair the error propagates: the LLM check is recorded as not run, never as passed."""
    from spectract.bundle import load_bundle
    from spectract.checks.context import CheckContext
    from spectract.checks.llm_checks import run_llm_checks
    from spectract.models import EvidenceKind

    calls = []

    def handler(request):
        calls.append(1)
        return _reply('{"findings": "none"}')

    c = _mock_client(handler)
    with pytest.raises(InvalidOutput):
        c.structured("s", "u", FINDINGS_SCHEMA)
    assert len(calls) == 2  # first try + exactly one repair

    bundle_dir = DATASET / "T1-loyalty-discount__correct"
    if not bundle_dir.exists():
        pytest.skip("planted-defect dataset not built")
    ctx = CheckContext(bundle=load_bundle(bundle_dir), llm=c)
    assert run_llm_checks(ctx) is False
    assert {n.check for n in ctx.not_checked} >= {"llm_spec_review", "llm_business_fit", "llm_antipatterns", "llm_doc_review"}
    assert not [e for e in ctx.evidence if e.kind == EvidenceKind.LLM]


def test_json_modes_and_downgrade():
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if body.get("response_format", {}).get("type") == "json_schema":
            return httpx.Response(400, json={"error": {"message": "response_format json_schema not supported"}})
        return _reply('{"ok": true}')

    assert _mock_client(handler, "json_schema").structured("s", "u", OK_SCHEMA) == {"ok": True}
    assert bodies[0]["response_format"]["json_schema"]["schema"] == OK_SCHEMA
    assert bodies[1]["response_format"] == {"type": "json_object"}
    bodies.clear()
    _mock_client(handler, "prompt").structured("s", "u", OK_SCHEMA)
    assert "response_format" not in bodies[0] and "JSON schema" in bodies[0]["messages"][0]["content"]
    with pytest.raises(ValueError):
        OpenAICompatibleClient("custom", "", "m", "m", base_url="https://x.example/v1", json_mode="yaml")


def test_custom_endpoint_without_key_sends_no_authorization():
    c = _mock_client(lambda r: _reply("{}"))
    keyless = OpenAICompatibleClient("custom", "", "m", "m", base_url="https://x.example/v1",
                                     extra_headers={"api-key": "azure-style"})
    assert c.http.headers["authorization"] == "Bearer sk-local"
    assert "authorization" not in keyless.http.headers and keyless.http.headers["api-key"] == "azure-style"


# ------------------------------------------------------------------ settings and per-project override
def _signup(client, email):
    from spectract import auth

    auth._attempts.clear()
    r = client.post("/api/auth/signup", json={"email": email, "password": "correct horse battery", "name": email.split("@")[0],
                                              "invite_code": "invite-123"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_custom_endpoint_settings_keep_secrets_server_side(monkeypatch):
    from spectract import jobs, workspace

    monkeypatch.setattr(jobs, "enqueue", lambda *a, **k: None)
    monkeypatch.setenv(ALLOW_PRIVATE_ENV, "false")
    with TestClient(app) as c:
        uid = _signup(c, "byom-user@example.org")
        r = c.put("/api/settings/llm", json={"provider": "custom", "base_url": "http://127.0.0.1:9/v1", "check_model": "m"})
        assert r.status_code == 400 and "loopback" in r.json()["detail"]
        monkeypatch.setenv(ALLOW_PRIVATE_ENV, "true")
        r = c.put("/api/settings/llm", json={"provider": "custom", "base_url": "http://127.0.0.1:9/v1",
                                             "check_model": "qwen", "json_mode": "json_schema", "api_key": "sk-secret-123456",
                                             "headers": {"X-Gateway-Key": "gw-secret-abcdef"}})
        assert r.status_code == 200, r.text
        public = c.get("/api/settings").json()["llm"]
        text = json.dumps(public)
        assert "sk-secret-123456" not in text and "gw-secret-abcdef" not in text
        assert public["ready"] and public["base_url"] == "http://127.0.0.1:9/v1/chat/completions"
        assert public["header_names"] == ["X-Gateway-Key"] and public["json_mode"] == "json_schema"
        cfg = workspace.llm_config(uid)
        assert cfg["api_key"] == "sk-secret-123456" and cfg["headers"] == {"X-Gateway-Key": "gw-secret-abcdef"}
        # same server, new model: secrets stay; a different server: secrets are dropped, never sent there
        c.put("/api/settings/llm", json={"provider": "custom", "base_url": "http://127.0.0.1:9/v1", "check_model": "other"})
        assert workspace.llm_config(uid)["api_key"] == "sk-secret-123456"
        c.put("/api/settings/llm", json={"provider": "custom", "base_url": "http://localhost:10/v1", "check_model": "other"})
        cfg = workspace.llm_config(uid)
        assert cfg["api_key"] is None and cfg["headers"] == {} and cfg["ready"]  # keyless custom endpoint is fine


def test_project_llm_overrides_the_user_llm(monkeypatch):
    from spectract import jobs, workspace

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda mr_id, user_id=None: queued.append(mr_id))
    monkeypatch.setenv(ALLOW_PRIVATE_ENV, "true")
    with TestClient(app) as alice, TestClient(app) as bob:
        aid = _signup(alice, "proj-alice@example.org")
        _signup(bob, "proj-bob@example.org")
        with session() as db:
            repo = RepoRow(full_name="acme/shop", owner_id=aid)
            db.add(repo)
            db.commit()
            repo_id = repo.id
            db.add(MergeRequestRow(id=f"acme-pr-{aid}", title="pr", bundle_path="/x", owner_id=aid, source="github",
                                   repo="acme/shop", status="needs_llm"))
            db.commit()
        alice.put("/api/settings/llm", json={"provider": "openrouter", "api_key": "sk-or-v1-alice-own-key"})
        with session() as db:
            row = db.get(MergeRequestRow, f"acme-pr-{aid}")
        key = workspace.project_key_for_mr(row)
        assert key == f"repo:{repo_id}"
        llm, source = get_llm_for_project(key, aid)
        assert source["scope"] == "user" and llm.name == "openrouter"

        state = alice.get("/api/project-llm", params={"project": "acme/shop"}).json()
        assert state["can_manage"] and state["config"] is None and state["effective"]["scope"] == "user"
        r = alice.put("/api/project-llm", params={"project": "acme/shop"},
                      json={"provider": "custom", "base_url": "http://10.0.0.8:8000/v1", "check_model": "llama-70b"})
        assert r.status_code == 200, r.text
        assert r.json()["effective"]["scope"] == "project" and r.json()["effective"]["check_model"] == "llama-70b"
        assert f"acme-pr-{aid}" in queued  # waiting merge requests of the project start now
        llm, source = get_llm_for_project(key, aid)
        assert source["scope"] == "project" and llm.name == "custom" and llm.check_model == "llama-70b"

        # not a member: bob neither sees nor changes alice's project; the shared demo project is admin-only
        assert bob.get("/api/project-llm", params={"project": "acme/shop"}).status_code == 404
        assert bob.put("/api/project-llm", params={"project": "acme/shop"},
                       json={"provider": "custom", "base_url": "http://10.0.0.9/v1", "check_model": "x"}).status_code == 404
        local = bob.get("/api/project-llm", params={"project": "local"}).json()
        assert local["can_manage"] is False
        assert bob.put("/api/project-llm", params={"project": "local"},
                       json={"provider": "custom", "base_url": "http://10.0.0.9/v1", "check_model": "x"}).status_code == 403

        # removing the override falls back to the user's own LLM
        assert alice.delete("/api/project-llm", params={"project": "acme/shop"}).json()["effective"]["scope"] == "user"
        assert get_llm_for_project(key, aid)[1]["scope"] == "user"
        # neither configured: nothing to analyse with
        assert get_llm_for_project(key, None) == (None, {"scope": "none", "project": key})


# ------------------------------------------------------------------ qualification
class StubLLM(LLMClient):
    """Answers the check prompts from the answer key: one finding per defective artifact with a real quote,
    one unverifiable quote, and the first doc-review answer of doc_error bundles is not JSON (repaired)."""

    name = "stub"
    check_model = link_model = "stub-model"

    def __init__(self, silent: bool = False):
        self.silent = silent
        self.current = ""
        self.invalid_sent: set[str] = set()

    def _complete_json(self, system, user, schema, model):
        import yaml

        if "verdicts" in schema["properties"]:
            return {"verdicts": []}
        if self.silent:
            return {"findings": []}
        bundle = DATASET / self.current
        if "documentation changes" in user and "doc_error" in self.current and self.current not in self.invalid_sent:
            self.invalid_sent.add(self.current)
            raise InvalidOutput("no JSON object in the reply", "I think the README is wrong.")
        if "For every acceptance criterion" not in user:
            return {"findings": []}
        truth = yaml.safe_load((bundle / "ground_truth.yaml").read_text())
        line = next(ln for ln in (bundle / "repo" / "README.md").read_text().splitlines() if len(ln.strip()) > 6)
        findings = [{"artifact": a, "question": "business_fit", "severity": "medium", "message": "planted",
                     "quote": line, "requirement_ids": []} for a in truth["defective"]]
        if self.current.endswith("business_rule"):
            findings.append({"artifact": "code", "question": "business_fit", "severity": "low", "message": "made up",
                             "quote": "this sentence appears nowhere in the bundle", "requirement_ids": []})
        return {"findings": findings}


def _run_qualify(llm):
    from spectract.qualify import qualify

    def progress(done, total, current):
        llm.current = current

    return qualify(llm, dataset_dir=DATASET, progress=progress)


@pytest.mark.skipif(not DATASET.exists(), reason="planted-defect dataset not built")
def test_qualification_scores_a_good_model():
    from spectract.qualify import to_markdown

    result = _run_qualify(StubLLM())
    m = result["metrics"]
    assert len(result["bundles"]) == 8 and m["defective_artifacts"] == 7 and m["clean_artifacts"] == 14
    assert m["caught"] == 7 and m["catch_rate"] == 1.0
    assert m["false_alarms"] == 0 and m["false_alarm_rate"] == 0
    assert m["quotes_kept"] == 7 and m["quotes_dropped"] == 1 and m["quote_validity"] == 0.875
    assert m["repaired_calls"] == 2 and m["compliance_after_repair"] == 1.0
    assert m["first_try_compliance"] == round((m["calls"] - 2) / m["calls"], 4)
    assert m["llm_checks_ran"] == m["llm_checks_total"] == 32
    assert m["latency"]["mean"] is not None and m["tokens"] is None
    assert result["recommendation"]["max_level"] == 100
    assert "Model qualification" in to_markdown(result)


@pytest.mark.skipif(not DATASET.exists(), reason="planted-defect dataset not built")
def test_qualification_of_a_silent_model_stops_at_60():
    result = _run_qualify(StubLLM(silent=True))
    m, rec = result["metrics"], result["recommendation"]
    assert m["catch_rate"] == 0 and m["quote_validity"] is None and m["compliance_after_repair"] == 1.0
    assert rec["max_level"] == 60
    assert rec["levels"]["80"]["status"] == rec["levels"]["100"]["status"] == "not_recommended"
    assert rec["levels"]["60"]["status"] == "recommended"


def test_recommendation_thresholds():
    from spectract.qualify import recommend_level

    good = {"first_try_compliance": 0.9, "compliance_after_repair": 1.0, "quote_validity": 0.9, "catch_rate": 0.8,
            "false_alarm_rate": 0.1}
    assert recommend_level(good)["max_level"] == 100
    assert recommend_level({**good, "first_try_compliance": 0.7})["max_level"] == 80
    assert recommend_level({**good, "catch_rate": 0.6})["max_level"] == 80
    assert recommend_level({**good, "compliance_after_repair": 0.85})["max_level"] == 60
    assert recommend_level({**good, "false_alarm_rate": 0.4})["max_level"] == 60
    noisy = recommend_level({**good, "false_alarm_rate": 0.6})
    assert noisy["levels"]["20"]["status"] == "noisy" and noisy["levels"]["0"]["status"] == "recommended"
    assert recommend_level({})["max_level"] == 60


@pytest.mark.skipif(not DATASET.exists(), reason="planted-defect dataset not built")
def test_qualification_job_via_api(monkeypatch):
    import time

    from spectract import jobs
    from spectract import qualify as qualify_mod
    from spectract.llm import base as llm_base

    monkeypatch.setattr(jobs, "enqueue", lambda *a, **k: None)
    monkeypatch.setenv(ALLOW_PRIVATE_ENV, "true")
    monkeypatch.setattr(qualify_mod, "QUALIFY_BUNDLES", qualify_mod.QUALIFY_BUNDLES[:2])
    # CI installs the package non-editable, so settings.dataset_dir points into site-packages; use the repo's dataset
    import dataclasses
    monkeypatch.setattr(qualify_mod, "settings", dataclasses.replace(qualify_mod.settings, dataset_dir=DATASET))
    monkeypatch.setattr(llm_base, "client_from_config", lambda cfg: StubLLM(silent=True))
    with TestClient(app) as c, TestClient(app) as other:
        _signup(c, "qualify-user@example.org")
        _signup(other, "qualify-other@example.org")
        assert c.post("/api/llm/qualify", json={}).status_code == 400  # nothing configured yet
        c.put("/api/settings/llm", json={"provider": "custom", "base_url": "http://127.0.0.1:9/v1", "check_model": "stub"})
        job = c.post("/api/llm/qualify", json={}).json()
        for _ in range(200):
            job = c.get(f"/api/llm/qualify/{job['id']}").json()
            if job["status"] != "running":
                break
            time.sleep(0.05)
        assert job["status"] == "done", job
        assert job["result"]["recommendation"]["max_level"] == 60 and job["progress"]["done"] == 2
        assert other.get(f"/api/llm/qualify/{job['id']}").status_code == 404
        q = c.get("/api/settings").json()["llm"]["qualification"]
        assert q["id"] == job["id"] and q["stale"] is False
        c.put("/api/settings/llm", json={"provider": "custom", "base_url": "http://127.0.0.1:9/v1", "check_model": "bigger"})
        assert c.get("/api/settings").json()["llm"]["qualification"]["stale"] is True


# ------------------------------------------------------------------ migration of an old database
OLD_COMMIT = "734f295"


def test_migration_from_the_schema_before_byom(tmp_path):
    """Build the database with db.py as it was before this feature (git history) and open it with the new code."""
    try:
        old_source = subprocess.run(["git", "show", f"{OLD_COMMIT}:backend/spectract/db.py"], cwd=ROOT, check=True,
                                    capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git history not available")
    db_file = tmp_path / "old.db"
    script = tmp_path / "make_old.py"
    (tmp_path / "old_db.py").write_text(old_source.replace("from .config", "from spectract.config")
                                        .replace("from .linking", "from spectract.linking"))
    script.write_text(
        "import sys; sys.path.insert(0, sys.argv[1]); import old_db\n"
        "old_db.Base.metadata.create_all(old_db.engine)\n"
        "with old_db.session() as db:\n"
        "    db.add(old_db.SettingRow(key='llm:1', value={'provider': 'openai', 'enabled': True}))\n"
        "    db.add(old_db.MergeRequestRow(id='old-1', title='t', bundle_path='/x', status='done'))\n"
        "    db.commit()\n")
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_file}", "SPECTRACT_ENV_FILE": "/dev/null"}
    subprocess.run([sys.executable, str(script), str(tmp_path)], check=True, env=env, cwd=ROOT / "backend")

    from sqlalchemy import create_engine, inspect
    from sqlalchemy.orm import Session

    from spectract import db as dbmod

    old_engine = dbmod.engine
    engine = create_engine(f"sqlite:///{db_file}", future=True)
    assert "secret_headers" not in {c["name"] for c in inspect(engine).get_columns("settings")}
    try:
        dbmod.engine = engine
        dbmod.init_db()
        dbmod.init_db()  # idempotent
    finally:
        dbmod.engine = old_engine
    insp = inspect(engine)
    assert "secret_headers" in {c["name"] for c in insp.get_columns("settings")}
    assert "llm_source" in {c["name"] for c in insp.get_columns("merge_requests")}
    assert insp.has_table("llm_qualifications")
    with Session(engine) as s:
        row = s.get(dbmod.SettingRow, "llm:1")
        assert row.value["provider"] == "openai" and row.secret_headers is None
        assert s.get(dbmod.MergeRequestRow, "old-1").llm_source is None
        s.add(dbmod.LLMQualificationRow(config_key="llm:1", fingerprint="f", status="done", progress={}))
        s.commit()
