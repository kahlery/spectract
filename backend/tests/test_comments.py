"""Commit comments: CRUD API, cache invalidation, and inclusion in LLM prompts & AI summary."""

import os
import tempfile
from pathlib import Path

if "DATABASE_URL" not in os.environ:
    _tmp = tempfile.mkdtemp()
    os.environ.update({
        "DATABASE_URL": f"sqlite:///{_tmp}/test.db",
        "SPECTRACT_DATA_DIR": _tmp,
        "SPECTRACT_LLM_PROVIDER": "none",
        "SPECTRACT_GITHUB_POLL_SECONDS": "0",
        "SPECTRACT_ENV_FILE": "/dev/null",
        "SPECTRACT_SIGNUP_CODE": "invite-123",
    })

from fastapi.testclient import TestClient

from spectract.api import app
from spectract.bundle import load_bundle
from spectract.checks.context import CheckContext
from spectract.checks.llm_checks import run_llm_checks
from spectract.db import CommitCommentRow, MergeRequestRow, init_db, session
from spectract.llm.base import LLMClient
from spectract.pipeline import analyze, bundle_fingerprint

DATASET = Path(__file__).resolve().parents[2] / "dataset" / "generated"


class RecordingLLM(LLMClient):
    name = "recording"
    check_model = link_model = "rec-model"

    def __init__(self) -> None:
        self.prompts: list[tuple[str, str]] = []

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        self.prompts.append((system, user))
        if "summary" in schema.get("properties", {}):
            return {"summary": "Summary influenced by commit comments."}
        return {"findings": []}


def test_commit_comments_api_crud():
    init_db()
    with session() as db:
        if db.get(MergeRequestRow, "mr-comments-test") is None:
            db.add(MergeRequestRow(id="mr-comments-test", title="Comments Test", bundle_path="/tmp", owner_id=None, status="done"))
        db.query(CommitCommentRow).filter(CommitCommentRow.mr_id == "mr-comments-test").delete()
        db.commit()

    with TestClient(app) as client:
        r = client.post("/api/auth/login", json={"email": "demo", "password": "demo"})
        assert r.status_code == 200, r.text

        assert client.get("/api/mrs/mr-comments-test/comments").json() == []
        assert client.post("/api/mrs/mr-comments-test/comments", json={"body": "   "}).status_code == 400

        created = client.post(
            "/api/mrs/mr-comments-test/comments",
            json={"body": "Please double check rounding logic.", "commit_ref": "abc1234"},
        )
        assert created.status_code == 200, created.text
        c = created.json()
        assert c["body"] == "Please double check rounding logic."
        assert c["commit_ref"] == "abc1234"

        listed = client.get("/api/mrs/mr-comments-test/comments").json()
        assert len(listed) == 1 and listed[0]["id"] == c["id"]

        deleted = client.delete(f"/api/mrs/mr-comments-test/comments/{c['id']}")
        assert deleted.status_code == 200
        assert client.get("/api/mrs/mr-comments-test/comments").json() == []


def test_commit_comments_reach_llm_checks_summary_and_fingerprint():
    bundle_dir = DATASET / "T1-loyalty-discount__correct"
    if not bundle_dir.exists():
        return

    b1 = load_bundle(bundle_dir)
    b2 = load_bundle(bundle_dir)
    b2.texts["commit_comments"] = "[Comment #1 by dev on abc1234]\nMARKER_COMMENT_TEXT"
    assert bundle_fingerprint(b1, "rec:rec-model") != bundle_fingerprint(b2, "rec:rec-model")

    llm = RecordingLLM()
    ctx = CheckContext(bundle=b2, llm=llm)
    assert run_llm_checks(ctx) is True
    assert ctx.results.get("llm_summary") == "Summary influenced by commit comments."
    # All 4 checks + 1 summary call should have received the raw commit comment text
    assert len(llm.prompts) == 5
    assert all("MARKER_COMMENT_TEXT" in user for _, user in llm.prompts)

    llm2 = RecordingLLM()
    report = analyze(
        bundle_dir,
        llm=llm2,
        use_cache=False,
        execute_code=False,
        commit_comments=[{"author": "alice", "commit_ref": "deadbee", "body": "PIPELINE_COMMENT_MARKER"}],
    )
    assert report.llm_summary == "Summary influenced by commit comments."
    assert any("PIPELINE_COMMENT_MARKER" in user for _, user in llm2.prompts)


def test_gemini_and_gemma_pricing_and_client():
    from spectract.llm.base import build_client, estimate_cost

    assert estimate_cost("gemini-4-neon", 1_000_000, 1_000_000) == 18.0
    assert estimate_cost("google/gemini-4-neon:batch", 1_000_000, 1_000_000) == 9.0
    assert estimate_cost("gemini-3.8-flash", 1_000_000, 1_000_000) == 4.5
    assert estimate_cost("gemini-3.5-flash-lite", 1_000_000, 1_000_000) == 2.8
    assert estimate_cost("gemini-3.5-flash", 1_000_000, 1_000_000) == 10.5
    assert estimate_cost("gemini-2.5-flash-lite", 1_000_000, 1_000_000) == 0.5
    assert estimate_cost("google/gemma-4-26b-a4b-it", 1_000_000, 1_000_000) == 0.149

    c = build_client("gemini", "AIza-test-key", "gemini-3.8-flash", "gemini-3.1-flash-lite")
    assert c.name == "gemini"
    assert c.check_model == "gemini-3.8-flash"
    assert c.link_model == "gemini-3.1-flash-lite"
