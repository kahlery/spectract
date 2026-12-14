"""FastAPI service: import merge requests, run the checks, serve analyses per strictness level, record review decisions."""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .bundle import load_bundle
from .config import settings
from . import auth, google_auth, jobs, workspace
from .db import (CommitCommentRow, EmbeddingRow, LLMQualificationRow, MergeRequestRow, RepoRow, ReviewRow, SettingRow,
                 UserRow, init_db, search_embeddings, session)
from .decision import DEFAULT_LEVEL, decide, level_aliases, load_profiles, resolve_level
from .linking import embedder
from .llm.base import build_client
from .models import CheckReport


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    jobs.start_background()
    yield


app = FastAPI(title="Spectract", version=__version__, lifespan=lifespan,
              description="Knowing what to judge and what to trust in AI-generated software.")
_OPEN_PATHS = {"/api/health", "/api/auth/config", "/api/auth/signup", "/api/auth/login", "/api/auth/logout",
               "/api/auth/google/start", "/api/auth/google/callback"}


@app.middleware("http")
async def require_session(request: Request, call_next):
    """Every API call needs a signed-in user, except health and the sign-in endpoints. The UI files are public."""
    request.state.user = None
    path = request.url.path
    if path.startswith("/api/"):
        request.state.user = auth.user_for_token(request.cookies.get(auth.COOKIE))
        if request.state.user is None and path not in _OPEN_PATHS and request.method != "OPTIONS":
            return JSONResponse({"detail": "sign in required"}, status_code=401)
        if auth.is_demo(request.state.user) and path not in _OPEN_PATHS and not _demo_may(request.method, path):
            return JSONResponse({"detail": "The demo account cannot do this. Create your own account to use it."},
                                status_code=403)
    return await call_next(request)


# The demo account may read, (re)run analyses (within its daily allowance) and submit reviews - nothing else.
# An allowlist: routes added later stay closed to it until they are added here.
_DEMO_WRITES = [re.compile(p) for p in (r"/api/mrs/[^/]+/analyze", r"/api/mrs/reanalyze",
                                         r"/api/mrs/[^/]+/reviews", r"/api/mrs/[^/]+/comments")]
_DEMO_DELETES = [re.compile(p) for p in (r"/api/mrs/[^/]+/comments/\d+",)]
_DEMO_HIDDEN_READS = [re.compile(p) for p in (r"/api/github/suggest", r"/api/reviews/export")]


def _demo_may(method: str, path: str) -> bool:
    if method in ("GET", "HEAD", "OPTIONS"):
        return not any(p.fullmatch(path) for p in _DEMO_HIDDEN_READS)
    if method == "DELETE":
        return any(p.fullmatch(path) for p in _DEMO_DELETES)
    return method == "POST" and any(p.fullmatch(path) for p in _DEMO_WRITES)


def me(request: Request) -> UserRow:
    return request.state.user


def _client(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")


def _set_session(request: Request, response: Response, user: UserRow) -> None:
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(auth.COOKIE, auth.create_session(user.id), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=secure, path="/")


# --------------------------------------------------------------------------- accounts
class SignupIn(BaseModel):
    email: str
    password: str
    name: str = ""
    invite_code: str = ""


class LoginIn(BaseModel):
    email: str
    password: str


@app.get("/api/auth/config")
def auth_config() -> dict:
    with session() as db:
        has_users = db.query(UserRow).filter(UserRow.email != auth.DEMO_LOGIN).count() > 0
    return {"invite_required": bool(auth.signup_code()), "has_users": has_users, "google": google_auth.enabled(),
            "executes_code": settings.execute_code, "demo": settings.demo_login}


def _base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


def _auth_error_redirect(message: str) -> RedirectResponse:
    from urllib.parse import quote

    return RedirectResponse(f"/#/signin?error={quote(message)}", status_code=303)


@app.get("/api/auth/google/start")
def google_start(request: Request, mode: str = "login", invite: str = "") -> RedirectResponse:
    if not google_auth.enabled():
        return _auth_error_redirect("Google sign-in is not configured on this server.")
    try:
        auth.check_rate(f"google:{_client(request)}", limit=20)
        if mode == "signup":
            auth.check_invite(invite)  # fail early, before the round trip to Google
    except auth.AuthError as exc:
        return _auth_error_redirect(str(exc))
    url = google_auth.start(_base_url(request), "signup" if mode == "signup" else "login", invite if mode == "signup" else None)
    return RedirectResponse(url, status_code=303)


@app.get("/api/auth/google/callback")
def google_callback(request: Request, state: str = "", code: str = "", error: str = "") -> RedirectResponse:
    if error or not code:
        return _auth_error_redirect("Google sign-in was cancelled.")
    try:
        profile, pending = google_auth.finish(state, code)
        user = auth.google_user(profile["sub"], profile["email"], bool(profile.get("email_verified")),
                                profile.get("name") or "", pending["invite"])
    except ValueError as exc:
        return _auth_error_redirect(str(exc))
    except auth.AuthError as exc:
        return _auth_error_redirect(str(exc))
    response = RedirectResponse("/#/mrs", status_code=303)
    _set_session(request, response, user)
    return response


@app.post("/api/auth/signup")
def signup(body: SignupIn, request: Request, response: Response) -> dict:
    try:
        auth.check_rate(f"signup:{_client(request)}", limit=5)
        user = auth.signup(body.email, body.password, body.name, body.invite_code)
    except auth.AuthError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    _set_session(request, response, user)
    return auth.public_user(user)


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response) -> dict:
    try:
        auth.check_rate(f"login:{_client(request)}")
        if body.email.strip().lower() != auth.DEMO_LOGIN:  # many people share the demo account: limit per client only
            auth.check_rate(f"login:{body.email.strip().lower()}")
        user = auth.login(body.email, body.password)
    except auth.AuthError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    if auth.is_demo(user):
        _ensure_demo_data(user)
    _set_session(request, response, user)
    return auth.public_user(user)


@app.post("/api/auth/logout")
def logout(request: Request, response: Response) -> dict:
    auth.end_session(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def whoami(request: Request) -> dict:
    user = me(request)
    out = auth.public_user(user)
    if auth.is_demo(user):
        out["demo_usage"] = workspace.demo_usage()
    return out


# --------------------------------------------------------------------------- meta
@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "version": __version__, "database": settings.database_url.split(":")[0]}


@app.get("/api/profiles")
def profiles() -> dict:
    """The strictness levels keyed "0" ... "100" (the former profile names lean/balanced/strict are 20/60/100)."""
    return load_profiles()


@app.get("/api/levels")
def levels() -> dict:
    return {"levels": list(load_profiles().values()), "default": DEFAULT_LEVEL, "aliases": level_aliases()}


def _level_or_400(value: int | str | None) -> int:
    try:
        return resolve_level(value)
    except KeyError as exc:
        raise HTTPException(400, str(exc.args[0])) from None


# --------------------------------------------------------------------------- merge requests
class ImportRequest(BaseModel):
    path: str


def _visible(row: MergeRequestRow | None, user: UserRow) -> bool:
    """Shared demo merge requests (no owner) are visible to everyone; everything else only to its owner."""
    if row is not None and auth.is_demo(user):
        return row.owner_id is None and (row.source or "local") != "github"
    return row is not None and (row.owner_id is None or row.owner_id == user.id)


def _get_mr(mr_id: str, user: UserRow) -> MergeRequestRow:
    with session() as db:
        row = db.get(MergeRequestRow, mr_id)
    if not _visible(row, user):
        raise HTTPException(404, "unknown merge request")  # same answer whether it exists or belongs to someone else
    return row


def _import(path: Path) -> MergeRequestRow:
    bundle = load_bundle(path)
    with session() as db:
        row = db.get(MergeRequestRow, bundle.id)
        if row is None:
            row = MergeRequestRow(id=bundle.id, title=bundle.title, bundle_path=str(path))
            db.add(row)
        else:
            row.bundle_path, row.title = str(path), bundle.title
        db.commit()
        return row


@app.post("/api/mrs/import")
def import_bundle(req: ImportRequest, request: Request) -> dict:
    if not me(request).is_admin:
        raise HTTPException(403, "only the administrator can import bundles from the server's disk")
    path = Path(req.path).expanduser().resolve()
    if not (path / "mr.yaml").exists() and not (path / "spec.md").exists():
        raise HTTPException(400, f"{path} is not a merge-request bundle")
    row = _import(path)
    jobs.enqueue(row.id, me(request).id)
    return {"id": row.id}


@app.post("/api/dataset/import")
def import_dataset(analyze_all: bool = True) -> dict:
    if not settings.dataset_dir.is_dir():
        raise HTTPException(404, f"dataset not found at {settings.dataset_dir}; run dataset/build_dataset.py")
    ids = _import_dataset_bundles()
    if analyze_all:
        for i in ids:
            with session() as db:
                done = db.get(MergeRequestRow, i).status == "done"
            if not done:
                jobs.enqueue(i)
    return {"imported": len(ids), "ids": ids}


def _import_dataset_bundles() -> list[str]:
    return [_import(path).id for path in sorted(p for p in settings.dataset_dir.iterdir() if (p / "mr.yaml").exists())]


_demo_data_lock = threading.Lock()


def _ensure_demo_data(user: UserRow) -> None:
    """The demo account finds the demo workspace ready: the planted-defect dataset imported (once, if missing) and
    every demo merge request that never got an analysis queued with the owner's LLM. Not counted against the
    daily allowance: it happens once per merge request, and analyses that already succeeded are not repeated."""
    with _demo_data_lock:
        with session() as db:
            has_demo = db.query(MergeRequestRow).filter(MergeRequestRow.owner_id.is_(None)).count() > 0
        if not has_demo and settings.dataset_dir.is_dir():
            try:
                _import_dataset_bundles()
            except Exception:  # noqa: BLE001 - the demo still signs in; the list is just empty
                import logging

                logging.getLogger("spectract.api").warning("could not import the demo dataset", exc_info=True)
        with session() as db:
            waiting = [m.id for m in _scoped(db.query(MergeRequestRow), user, LOCAL_PROJECT)
                       .filter(MergeRequestRow.status.in_(("imported", "queued", "needs_llm")))]
    for mr_id in waiting:
        jobs.enqueue(mr_id, user.id)


def _demo_allowance(user: UserRow, wanted: int) -> int:
    """How many of `wanted` analyses the user may start now: all for real accounts, the daily allowance for demo."""
    if not auth.is_demo(user) or wanted <= 0:
        return wanted
    granted = workspace.take_demo_analyses(wanted)
    if granted == 0:
        usage = workspace.demo_usage()
        raise HTTPException(429, f"The demo account has used its {usage['limit']} analyses for today. "
                                 "Try again tomorrow, or create your own account and add your LLM key.")
    return granted


@app.post("/api/mrs/{mr_id}/analyze")
def analyze_mr(mr_id: str, request: Request) -> dict:
    user = me(request)
    row = _get_mr(mr_id, user)
    if row.status in ("queued", "analyzing"):
        return {"status": row.status}  # already on its way; costs nothing
    _demo_allowance(user, 1)
    jobs.enqueue(mr_id, user.id)
    return {"status": "queued"}


def _counts(report_json: str | None) -> dict:
    if not report_json:
        return {}
    report = CheckReport.model_validate_json(report_json)
    out = {}
    for p in load_profiles():
        a = decide(report, p)
        out[p] = {"judge": sum(v.decision == "JUDGE" for v in a.verdicts),
                  "trust": sum(v.decision == "TRUST" for v in a.verdicts),
                  "verdicts": {v.artifact.value: v.decision for v in a.verdicts}}
    sev: dict[str, int] = {}
    checks: dict[str, int] = {}
    for f in report.findings:
        sev[f.severity] = sev.get(f.severity, 0) + 1
        if f.severity in ("medium", "high"):
            checks[f.check] = checks.get(f.check, 0) + 1
    out["_findings"] = sev  # type: ignore[assignment]
    out["_checks"] = checks  # type: ignore[assignment]
    out["_llm"] = report.llm_provider  # type: ignore[assignment]
    return out


LOCAL_PROJECT = workspace.LOCAL_PROJECT


def _scoped(query, user: UserRow, project: str | None):
    """Merge requests this user may see, optionally narrowed to one project."""
    shared_local = MergeRequestRow.owner_id.is_(None) & ((MergeRequestRow.source.is_(None)) | (MergeRequestRow.source != "github"))
    own = MergeRequestRow.owner_id == user.id
    if project == LOCAL_PROJECT or auth.is_demo(user):  # the demo account sees only the demo workspace
        return query.filter(shared_local)
    if project and project != "all":
        return query.filter(own, MergeRequestRow.repo == project)
    return query.filter(shared_local | own)


@app.get("/api/projects")
def list_projects(request: Request) -> list[dict]:
    """A project is one of the user's connected GitHub repositories, or the shared demo workspace."""
    user = me(request)
    with session() as db:
        mrs = _scoped(db.query(MergeRequestRow), user, "all").all()
        repos = db.query(RepoRow).filter(RepoRow.owner_id == user.id).order_by(RepoRow.full_name).all()
        local = [m for m in mrs if (m.source or "local") != "github"]
        out = [{"id": LOCAL_PROJECT, "name": "Demo & local bundles", "kind": "local", "merge_requests": len(local),
                "analysed": sum(m.status == "done" for m in local)}]
        for r in repos:
            own = [m for m in mrs if m.repo == r.full_name and m.owner_id == user.id]
            out.append({"id": r.full_name, "name": r.full_name, "kind": "github", "repo_id": r.id,
                        "merge_requests": sum(m.pr_state == "open" for m in own), "analysed": sum(m.status == "done" for m in own),
                        "enabled": r.enabled, "last_synced": r.last_synced, "last_error": r.last_error,
                        "skipped_forks": r.skipped_forks or 0, "include_forks": r.include_forks})
        return out


@app.get("/api/mrs")
def list_mrs(request: Request, project: str | None = None) -> list[dict]:
    user = me(request)
    with session() as db:
        rows = _scoped(db.query(MergeRequestRow), user, project).order_by(MergeRequestRow.id).all()
        reviews = {}
        for r in db.query(ReviewRow).filter(ReviewRow.user_id == user.id).all():
            reviews[r.mr_id] = reviews.get(r.mr_id, 0) + 1
        # first come, first shown: oldest merge request at the top
        rows.sort(key=lambda r: (r.created_at.timestamp() if r.created_at else 0, r.id))
        return [{"id": r.id, "title": r.title, "status": r.status, "error": r.error,
                 "created_at": r.created_at, "analyzed_at": r.analyzed_at, "duration": _duration(r.report_json),
                 "counts": _counts(r.report_json), "reviews": reviews.get(r.id, 0),
                 **_source(r)} for r in rows]


def _duration(report_json: str | None) -> float | None:
    """How long the last analysis took, in seconds (sum of the pipeline step timings)."""
    if not report_json:
        return None
    try:
        timings = json.loads(report_json).get("timings") or {}
        return round(sum(float(v) for v in timings.values()), 1) if timings else None
    except (ValueError, TypeError, AttributeError):
        return None


def _source(r: MergeRequestRow) -> dict:
    return {"source": r.source or "local", "repo": r.repo, "pr_number": r.pr_number, "pr_url": r.pr_url,
            "pr_state": r.pr_state, "head_sha": r.head_sha, "pr_created_at": r.pr_created_at}


@app.get("/api/mrs/{mr_id}")
def get_mr(mr_id: str, request: Request, level: str | None = None, profile: str | None = None) -> dict:
    """`level` is 0, 20, ..., 100; `profile` is the older name for it and also accepts lean, balanced, strict."""
    lvl = _level_or_400(level if level not in (None, "") else profile)
    row = _get_mr(mr_id, me(request))
    analysis = None
    if row.report_json:
        analysis = decide(CheckReport.model_validate_json(row.report_json), lvl).model_dump(mode="json")
    return {"id": row.id, "title": row.title, "status": row.status, "error": row.error, "analysis": analysis,
            "answer_key": _answer_key(row), "llm_source": json.loads(row.llm_source) if row.llm_source else None,
            **_source(row)}


def _answer_key(row: MergeRequestRow) -> dict | None:
    """The merge request's answer key: from the planted test set (read-only) or proposed/confirmed in the UI."""
    if row.truth_json:
        return {**json.loads(row.truth_json), "status": row.truth_status, "editable": row.owner_id is not None}
    truth_file = Path(row.bundle_path) / "ground_truth.yaml"
    if row.owner_id is None and truth_file.exists():
        import yaml

        t = yaml.safe_load(truth_file.read_text()) or {}
        return {"defective": t.get("defective", []), "defect_type": t.get("defect_type", "none"),
                "description": t.get("description", ""), "status": "test_set", "editable": False}
    return None


def _own_mr(db, mr_id: str, user: UserRow) -> MergeRequestRow:
    row = db.get(MergeRequestRow, mr_id)
    if row is None or row.owner_id != user.id:
        raise HTTPException(404, "merge request not found in your workspace")
    return row


@app.post("/api/mrs/{mr_id}/answer-key/propose")
def propose_answer_key(mr_id: str, request: Request) -> dict:
    """Ask the user's LLM to draft the answer key. It stays a proposal until a human confirms it."""
    from .labeling import propose_answer_key as propose
    from .llm.base import get_llm_for_user

    user = me(request)
    with session() as db:
        row = _own_mr(db, mr_id, user)
        path = row.bundle_path
    llm = get_llm_for_user(user.id)
    if llm is None:
        raise HTTPException(400, "Add your LLM key in Settings first.")
    try:
        key = propose(load_bundle(path), llm)
    except Exception as exc:  # noqa: BLE001 - shown to the user
        raise HTTPException(502, f"The LLM could not propose an answer key: {str(exc)[:300]}") from exc
    with session() as db:
        row = _own_mr(db, mr_id, user)
        row.truth_json, row.truth_status = json.dumps(key), "proposed"
        db.commit()
        return _answer_key(row)


class AnswerKeyIn(BaseModel):
    defective: list[str]
    defect_type: str
    description: str = ""


@app.put("/api/mrs/{mr_id}/answer-key")
def confirm_answer_key(mr_id: str, body: AnswerKeyIn, request: Request) -> dict:
    """A human confirms (or edits and confirms) the answer key; only confirmed keys count in the evaluation."""
    from .labeling import clean_answer_key

    user = me(request)
    with session() as db:
        row = _own_mr(db, mr_id, user)
        previous = json.loads(row.truth_json) if row.truth_json else {}
        key = {**clean_answer_key(body.model_dump()), "evidence": previous.get("evidence", []),
               "proposed_by": previous.get("model"), "confirmed_by": user.email}
        row.truth_json, row.truth_status = json.dumps(key), "confirmed"
        db.commit()
        return _answer_key(row)


@app.delete("/api/mrs/{mr_id}/answer-key")
def clear_answer_key(mr_id: str, request: Request) -> dict:
    user = me(request)
    with session() as db:
        row = _own_mr(db, mr_id, user)
        row.truth_json, row.truth_status = None, None
        db.commit()
    return {"answer_key": None}


@app.get("/api/mrs/{mr_id}/artifacts")
def get_artifacts(mr_id: str, request: Request) -> dict:
    row = _get_mr(mr_id, me(request))
    b = load_bundle(row.bundle_path)
    files = {}
    for p in b.changed_files():
        files[p] = {"head": b.repo_files.get(p), "base": (b.base_files or {}).get(p), "diff": b.unified_diff(p),
                    "kind": "test" if b.is_test_file(p) else "doc" if b.is_doc_file(p) else "source"}
    return {"texts": b.texts, "files": files, "agent_report": b.meta.get("agent_report"),
            "regression_tests": sorted(b.regression_files)}


@app.get("/api/mrs/{mr_id}/search")
def search(mr_id: str, q: str, request: Request, k: int = 8) -> list[dict]:
    _get_mr(mr_id, me(request))
    with session() as db:
        return search_embeddings(db, mr_id, embedder().embed(q), k)


# --------------------------------------------------------------------------- commit comments
class CommitCommentIn(BaseModel):
    body: str
    author: str = ""
    commit_ref: str = ""


def _comment_dict(c: CommitCommentRow) -> dict:
    return {
        "id": c.id,
        "mr_id": c.mr_id,
        "author": c.author,
        "commit_ref": c.commit_ref,
        "body": c.body,
        "created_at": c.created_at,
    }


@app.get("/api/mrs/{mr_id}/comments")
def list_comments(mr_id: str, request: Request) -> list[dict]:
    _get_mr(mr_id, me(request))
    with session() as db:
        rows = db.query(CommitCommentRow).filter(CommitCommentRow.mr_id == mr_id) \
            .order_by(CommitCommentRow.created_at, CommitCommentRow.id).all()
        return [_comment_dict(r) for r in rows]


@app.post("/api/mrs/{mr_id}/comments")
def add_comment(mr_id: str, comment: CommitCommentIn, request: Request) -> dict:
    user = me(request)
    _get_mr(mr_id, user)
    body = comment.body.strip()
    if not body:
        raise HTTPException(400, "comment body cannot be empty")
    with session() as db:
        row = CommitCommentRow(
            mr_id=mr_id,
            author=comment.author.strip() or user.name or user.email,
            user_id=user.id,
            commit_ref=comment.commit_ref.strip()[:100],
            body=body,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _comment_dict(row)


@app.delete("/api/mrs/{mr_id}/comments/{comment_id}")
def delete_comment(mr_id: str, comment_id: int, request: Request) -> dict:
    user = me(request)
    mr = _get_mr(mr_id, user)
    with session() as db:
        row = db.get(CommitCommentRow, comment_id)
        if row is None or row.mr_id != mr_id:
            raise HTTPException(404, "unknown comment")
        if row.user_id != user.id and not user.is_admin and mr.owner_id != user.id:
            raise HTTPException(403, "cannot delete another user's comment")
        db.delete(row)
        db.commit()
        return {"deleted": comment_id}


# --------------------------------------------------------------------------- reviews (KPI 5)
class ArtifactDecision(BaseModel):
    decision: Literal["approve", "reject", "skipped"]
    note: str = ""
    seconds: float = 0


class ReviewIn(BaseModel):
    reviewer: str = ""
    mode: Literal["with_spectract", "without_spectract"]
    profile: int | str = DEFAULT_LEVEL  # strictness level; lean/balanced/strict are accepted as 20/60/100
    merge_decision: Literal["approve", "request_changes"]
    decisions: dict[str, ArtifactDecision]
    defects_found: str = ""
    seconds: float


@app.post("/api/mrs/{mr_id}/reviews")
def add_review(mr_id: str, review: ReviewIn, request: Request) -> dict:
    user = me(request)
    _get_mr(mr_id, user)
    with session() as db:
        row = ReviewRow(mr_id=mr_id, reviewer=review.reviewer.strip() or user.name, user_id=user.id, mode=review.mode,
                        profile=str(_level_or_400(review.profile)),
                        merge_decision=review.merge_decision,
                        decisions={k: v.model_dump() for k, v in review.decisions.items()},
                        defects_found=review.defects_found, seconds=review.seconds)
        db.add(row)
        db.commit()
        return {"id": row.id}


@app.get("/api/mrs/{mr_id}/reviews")
def list_reviews(mr_id: str, request: Request) -> list[dict]:
    user = me(request)
    _get_mr(mr_id, user)
    with session() as db:
        rows = db.query(ReviewRow).filter(ReviewRow.mr_id == mr_id, ReviewRow.user_id == user.id) \
            .order_by(ReviewRow.created_at).all()
        return [_review_dict(r) for r in rows]


def _stored_level(value: str) -> int | None:
    """Reviews stored before strictness levels hold lean/balanced/strict."""
    try:
        return resolve_level(value)
    except KeyError:
        return None


def _review_dict(r: ReviewRow) -> dict:
    return {"id": r.id, "mr_id": r.mr_id, "reviewer": r.reviewer, "mode": r.mode, "profile": r.profile,
            "level": _stored_level(r.profile),
            "merge_decision": r.merge_decision, "decisions": r.decisions, "defects_found": r.defects_found,
            "seconds": r.seconds, "created_at": r.created_at}


@app.get("/api/reviews/summary")
def reviews_summary() -> dict:
    """Review test (KPI 5): time and defects found, with and without Spectract."""
    import yaml

    with session() as db:
        rows = db.query(ReviewRow).all()
        mrs = {m.id: m for m in db.query(MergeRequestRow).all()}
    modes: dict[str, dict] = {}
    for r in rows:
        m = modes.setdefault(r.mode, {"reviews": 0, "seconds": [], "defective": 0, "caught": 0, "false_rejects": 0})
        m["reviews"] += 1
        m["seconds"].append(r.seconds)
        truth = Path(mrs[r.mr_id].bundle_path) / "ground_truth.yaml" if r.mr_id in mrs else None
        defective = set(yaml.safe_load(truth.read_text())["defective"]) if truth and truth.exists() else None
        rejected = {a for a, d in r.decisions.items() if d.get("decision") == "reject"}
        if defective is not None:
            m["defective"] += len(defective)
            m["caught"] += len(defective & rejected)
            m["false_rejects"] += len(rejected - defective)
    out = {}
    for mode, m in modes.items():
        secs = sorted(m["seconds"])
        out[mode] = {"reviews": m["reviews"], "median_seconds": secs[len(secs) // 2] if secs else 0,
                     "mean_seconds": sum(secs) / len(secs) if secs else 0, "seconds": secs,
                     "defects_caught": m["caught"], "defective_artifacts": m["defective"],
                     "catch_rate": m["caught"] / m["defective"] if m["defective"] else None,
                     "false_rejects": m["false_rejects"]}
    return {"modes": out, "total": len(rows)}


@app.get("/api/reviews/export", response_class=PlainTextResponse)
def export_reviews(request: Request) -> str:
    """Anonymised review-test results joined with the planted-defect answer key (administrator only)."""
    import yaml

    if not me(request).is_admin:
        raise HTTPException(403, "only the administrator can export the review study")

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["review_id", "mr_id", "reviewer_hash", "mode", "level", "merge_decision", "seconds",
                     "defective_artifacts", "rejected_artifacts", "defects_found_by_reviewer", "all_defects_rejected"])
    with session() as db:
        rows = db.query(ReviewRow).order_by(ReviewRow.id).all()
        mrs = {m.id: m for m in db.query(MergeRequestRow).all()}
    import hashlib

    for r in rows:
        truth_file = Path(mrs[r.mr_id].bundle_path) / "ground_truth.yaml" if r.mr_id in mrs else None
        defective = yaml.safe_load(truth_file.read_text())["defective"] if truth_file and truth_file.exists() else []
        rejected = sorted(a for a, d in r.decisions.items() if d.get("decision") == "reject")
        writer.writerow([r.id, r.mr_id, hashlib.sha256(r.reviewer.encode()).hexdigest()[:10], r.mode,
                         _stored_level(r.profile), r.merge_decision, round(r.seconds, 1), ";".join(defective), ";".join(rejected),
                         r.defects_found.replace("\n", " "), all(a in rejected for a in defective)])
    return out.getvalue()


# --------------------------------------------------------------------------- settings (bring your own key / model)
class LLMSettingsIn(BaseModel):
    enabled: bool = True
    provider: str
    check_model: str | None = None
    link_model: str | None = None
    api_key: str | None = None  # None keeps the stored key, "" removes it
    # custom OpenAI-compatible endpoint only
    base_url: str | None = None
    json_mode: Literal["json_schema", "json_object", "prompt"] | None = None
    headers: dict[str, str] | None = None  # None keeps the stored headers, {} removes them


class LLMTestIn(BaseModel):
    provider: str | None = None
    api_key: str | None = None
    check_model: str | None = None
    base_url: str | None = None
    json_mode: Literal["json_schema", "json_object", "prompt"] | None = None
    headers: dict[str, str] | None = None
    project: str | None = None  # test with the stored secrets of this project's configuration instead of the user's


class GitHubSettingsIn(BaseModel):
    token: str | None = None


@app.get("/api/settings")
def get_settings(request: Request) -> dict:
    uid = me(request).id
    return {"llm": workspace.llm_settings_public(uid), "github": workspace.github_settings_public(uid)}


def _requeue_waiting(user: UserRow, project: str | None) -> None:
    """Everything this user sees that was waiting for an LLM (the shared demo set included) is analysed now."""
    with session() as db:
        waiting = [m.id for m in _scoped(db.query(MergeRequestRow), user, project)
                   .filter(MergeRequestRow.status == "needs_llm")]
    for mr_id in waiting:
        jobs.enqueue(mr_id, user.id)


@app.put("/api/settings/llm")
def put_llm_settings(body: LLMSettingsIn, request: Request) -> dict:
    uid = me(request).id
    if body.api_key is not None and not body.api_key.strip() and body.provider != "custom":
        raise HTTPException(400, "Spectract needs an LLM key; replace it instead of removing it")
    try:
        workspace.save_llm_settings(uid, True, body.provider, body.check_model, body.link_model, body.api_key,
                                    body.base_url, body.json_mode, body.headers)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    public = workspace.llm_settings_public(uid)
    if public["ready"]:
        _requeue_waiting(me(request), None)
    return public


def _stored_llm(user: UserRow, project: str | None) -> dict:
    if project:
        if not workspace.can_manage_project(project, user):
            raise HTTPException(403, "only project members can use this project's LLM settings")
        key = workspace.project_key_for(project, user.id)
        return (workspace.project_llm_config(key) if key else None) or {}
    return workspace.llm_config(user.id) or {}


@app.post("/api/settings/llm/test")
def test_llm(body: LLMTestIn, request: Request) -> dict:
    """One tiny structured call with the given (or stored) key, so the user knows the key and model work."""
    from urllib.parse import urlsplit

    from .llm.openrouter_client import normalize_base_url

    stored = _stored_llm(me(request), body.project)
    provider = body.provider or stored.get("provider") or "openrouter"
    if provider not in workspace.LLM_PROVIDERS:
        raise HTTPException(400, f"unknown provider {provider}")
    same = stored.get("provider") == provider
    base_url = None
    if provider == "custom":
        try:
            base_url = normalize_base_url(body.base_url or stored.get("base_url") or "")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        # stored secrets are only ever sent to the server they were saved for
        same = same and urlsplit(stored.get("base_url") or "").netloc == urlsplit(base_url).netloc
    key = body.api_key or (stored.get("api_key") if same else None)
    headers = body.headers if body.headers is not None else (stored.get("headers") if same else None)
    if not key and provider != "custom":
        raise HTTPException(400, "no API key given or stored for this provider")
    defaults = workspace.LLM_PROVIDERS[provider]
    model = body.check_model or (stored.get("check_model") if same else None) or defaults["check_model"]
    if not model:
        raise HTTPException(400, "enter a model name")
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
              "additionalProperties": False}
    try:
        client = build_client(provider, key, model, model, base_url=base_url, headers=headers,
                              json_mode=body.json_mode or (stored.get("json_mode") if same else None))
        result = client.structured("Reply with ok=true.", "Connectivity check.", schema, model, purpose="key_test")
    except Exception as exc:  # noqa: BLE001 - shown to the user
        return {"ok": False, "error": str(exc)[:400]}
    return {"ok": bool(result.get("ok")), "model": model}


# ------------------------------------------------------------------ per-project LLM
def _project_or_404(project: str, user: UserRow) -> str:
    key = workspace.project_key_for(project, user.id)
    if key is None:
        raise HTTPException(404, "unknown project")
    return key


def _project_llm_state(project: str, user: UserRow) -> dict:
    key = _project_or_404(project, user)
    config = workspace.project_llm_public(key)
    if auth.is_demo(user):
        from .llm.base import get_llm_for_project

        if config:  # not even the masked key hint
            config = {k: v for k, v in config.items() if k not in ("key_hint", "header_hints", "header_names")}
        try:
            _llm, effective = get_llm_for_project(key, user.id)
        except Exception:  # noqa: BLE001 - only a description is shown
            effective = {"scope": "none", "project": key}
    else:
        _cfg, effective = workspace.effective_llm_config(key, user.id)
    return {"project": project, "can_manage": workspace.can_manage_project(project, user), "config": config,
            "effective": effective}


@app.get("/api/project-llm")
def get_project_llm(project: str, request: Request) -> dict:
    """The project's own LLM configuration (no secrets) and which configuration its analyses use."""
    return _project_llm_state(project, me(request))


@app.put("/api/project-llm")
def put_project_llm(project: str, body: LLMSettingsIn, request: Request) -> dict:
    user = me(request)
    key = _project_or_404(project, user)
    if not workspace.can_manage_project(project, user):
        raise HTTPException(403, "only project members can change this project's LLM")
    existing = workspace.project_llm_config(key)
    if body.provider != "custom" and not (body.api_key or "").strip() and not (
            existing and existing.get("provider") == body.provider and existing.get("api_key")):
        raise HTTPException(400, "enter an API key for the project's LLM")
    try:
        workspace.save_project_llm(key, user, body.provider, body.check_model, body.link_model, body.api_key,
                                   body.base_url, body.json_mode, body.headers)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    state = _project_llm_state(project, user)
    if state["config"] and state["config"]["ready"]:
        _requeue_waiting(user, project)
    return state


@app.delete("/api/project-llm")
def delete_project_llm(project: str, request: Request) -> dict:
    user = me(request)
    key = _project_or_404(project, user)
    if not workspace.can_manage_project(project, user):
        raise HTTPException(403, "only project members can change this project's LLM")
    workspace.delete_project_llm(key)
    return _project_llm_state(project, user)


# ------------------------------------------------------------------ model qualification
class QualifyIn(BaseModel):
    project: str | None = None  # qualify this project's configuration instead of the user's


@app.post("/api/llm/qualify")
def start_qualify(body: QualifyIn, request: Request) -> dict:
    """Run the configured model on a fixed slice of the planted-defect set (background job; poll the result)."""
    from .qualify import start_qualification

    user = me(request)
    if body.project:
        if not workspace.can_manage_project(body.project, user):
            raise HTTPException(403, "only project members can qualify this project's LLM")
        pkey = _project_or_404(body.project, user)
        cfg = workspace.project_llm_config(pkey)
        config_key = workspace.project_llm_key(pkey)
    else:
        cfg = workspace.llm_config(user.id)
        config_key = workspace.user_llm_key(user.id)
    if not cfg or not cfg.get("ready"):
        raise HTTPException(400, "Save a complete LLM configuration first.")
    try:
        qid = start_qualification(config_key, cfg, user.id)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return _qualification(qid, user)


def _may_see_config(config_key: str, user: UserRow) -> bool:
    """The user's own configuration, the shared demo workspace's, or that of a repository the user connected."""
    if config_key == workspace.user_llm_key(user.id):
        return True
    project_key = config_key.removeprefix("llm:project:")
    if project_key == config_key:
        return False
    if project_key == workspace.LOCAL_PROJECT:
        return True
    if project_key.startswith("repo:") and project_key[5:].isdigit():
        with session() as db:
            repo = db.get(RepoRow, int(project_key[5:]))
            return repo is not None and repo.owner_id == user.id
    return False


def _qualification(qid: int, user: UserRow) -> dict:
    with session() as db:
        row = db.get(LLMQualificationRow, qid)
        if row is None or not _may_see_config(row.config_key, user):
            raise HTTPException(404, "unknown qualification")
        return workspace.qualification_dict(row)


@app.get("/api/llm/qualify/{qid}")
def get_qualify(qid: int, request: Request) -> dict:
    return _qualification(qid, me(request))


@app.put("/api/settings/github")
def put_github_settings(body: GitHubSettingsIn, request: Request) -> dict:
    uid = me(request).id
    workspace.save_github_token(uid, body.token)
    return workspace.github_settings_public(uid)


# --------------------------------------------------------------------------- GitHub repositories
class RepoIn(BaseModel):
    full_name: str
    include_forks: bool = False


class RepoPatch(BaseModel):
    enabled: bool | None = None
    include_forks: bool | None = None


def _repo_dict(r: RepoRow, counts: dict[str, int]) -> dict:
    return {"id": r.id, "full_name": r.full_name, "enabled": r.enabled, "include_forks": r.include_forks,
            "last_synced": r.last_synced, "last_error": r.last_error, "pull_requests": counts.get(r.full_name, 0),
            "poll_seconds": settings.github_poll_seconds}


def _own_repo(db, repo_id: int, user: UserRow) -> RepoRow:
    row = db.get(RepoRow, repo_id)
    if row is None or row.owner_id != user.id:
        raise HTTPException(404, "unknown repository")
    return row


@app.get("/api/repos")
def list_repos(request: Request) -> list[dict]:
    user = me(request)
    with session() as db:
        counts: dict[str, int] = {}
        for m in db.query(MergeRequestRow).filter(MergeRequestRow.source == "github", MergeRequestRow.pr_state == "open",
                                                  MergeRequestRow.owner_id == user.id):
            counts[m.repo] = counts.get(m.repo, 0) + 1
        return [_repo_dict(r, counts) for r in
                db.query(RepoRow).filter(RepoRow.owner_id == user.id).order_by(RepoRow.full_name).all()]


@app.post("/api/repos")
def add_repo(body: RepoIn, request: Request) -> dict:
    from .github import REPO_NAME, GitHub, GitHubError

    name = body.full_name.strip().removeprefix("https://github.com/").strip("/")
    if not REPO_NAME.match(name):
        raise HTTPException(400, "use the form owner/repository")
    try:
        info = GitHub(workspace.github_token(me(request).id)).repo(name)
    except GitHubError as exc:
        raise HTTPException(400, str(exc)) from exc
    name = info["full_name"]
    with session() as db:
        if db.query(RepoRow).filter(RepoRow.full_name == name, RepoRow.owner_id == me(request).id).first():
            raise HTTPException(409, "repository already connected")
        row = RepoRow(full_name=name, include_forks=body.include_forks, owner_id=me(request).id)
        db.add(row)
        db.commit()
        repo_id = row.id
    _start_sync(repo_id)
    with session() as db:
        return _repo_dict(db.get(RepoRow, repo_id), {})


_repo_cache: dict[int, tuple[float, list[dict]]] = {}


@app.get("/api/github/suggest")
def suggest_repos(request: Request, q: str = "") -> dict:
    """Repository suggestions for the connect box: the user's own repositories (with a token) plus GitHub search."""
    import time

    from .github import GitHub, GitHubError

    user = me(request)
    token = workspace.github_token(user.id)
    gh = GitHub(token)
    query = q.strip().removeprefix("https://github.com/").strip("/").lower()
    with session() as db:
        connected = {r.full_name.lower() for r in db.query(RepoRow).filter(RepoRow.owner_id == user.id)}

    def shape(r: dict, source: str) -> dict:
        return {"full_name": r["full_name"], "private": bool(r.get("private")), "description": (r.get("description") or "")[:140],
                "pushed_at": r.get("pushed_at"), "connected": r["full_name"].lower() in connected, "source": source}

    out: list[dict] = []
    error = None
    if token:
        cached = _repo_cache.get(user.id)
        if cached is None or time.time() - cached[0] > 300:
            try:
                cached = (time.time(), gh.user_repos())
                _repo_cache[user.id] = cached
            except GitHubError as exc:
                error, cached = str(exc), (time.time(), [])
        words = query.replace("/", " ").split()
        mine = [r for r in cached[1] if all(w in r["full_name"].lower() for w in words)]
        out += [shape(r, "yours") for r in mine[:8]]
    if len(query) >= 3 and len(out) < 8:
        try:
            seen = {r["full_name"].lower() for r in out}
            found = gh.search_repos(f"{query.replace('/', ' ')} in:name,full_name")
            out += [shape(r, "github") for r in found if r["full_name"].lower() not in seen][: 8 - len(out)]
        except GitHubError as exc:
            error = error or str(exc)
        except Exception:  # noqa: BLE001 - search is best effort (rate limits)
            pass
    return {"items": out, "has_token": bool(token), "error": error}


@app.patch("/api/repos/{repo_id}")
def patch_repo(repo_id: int, body: RepoPatch, request: Request) -> dict:
    with session() as db:
        row = _own_repo(db, repo_id, me(request))
        if body.enabled is not None:
            row.enabled = body.enabled
        if body.include_forks is not None:
            row.include_forks = body.include_forks
        db.commit()
        return _repo_dict(row, {})


@app.delete("/api/repos/{repo_id}")
def delete_repo(repo_id: int, request: Request) -> dict:
    with session() as db:
        row = _own_repo(db, repo_id, me(request))
        db.query(MergeRequestRow).filter(MergeRequestRow.repo == row.full_name,
                                         MergeRequestRow.owner_id == row.owner_id).delete()
        project_setting = db.get(SettingRow, workspace.project_llm_key(f"repo:{row.id}"))
        if project_setting is not None:
            db.delete(project_setting)
        db.delete(row)
        db.commit()
    return {"deleted": repo_id}


# --------------------------------------------------------------------------- analysis queue controls
class QueueScope(BaseModel):
    project: str | None = None


def _queue_state(user: UserRow, project: str | None) -> dict:
    with session() as db:
        rows = _scoped(db.query(MergeRequestRow), user, project).all()
        counts: dict[str, int] = {}
        for r in rows:
            counts[r.status] = counts.get(r.status, 0) + 1
    return {"paused": workspace.queue_paused(user.id), "queued": counts.get("queued", 0) + counts.get("imported", 0),
            "analyzing": counts.get("analyzing", 0), "parked": counts.get("paused", 0),
            "needs_llm": counts.get("needs_llm", 0), "done": counts.get("done", 0), "error": counts.get("error", 0)}


@app.get("/api/queue")
def queue_state(request: Request, project: str | None = None) -> dict:
    return _queue_state(me(request), project)


@app.post("/api/queue/pause")
def queue_pause(body: QueueScope, request: Request) -> dict:
    """Stop starting new analyses for this user. Running ones finish; waiting ones are parked as paused."""
    user = me(request)
    workspace.set_queue_paused(user.id, True)
    with session() as db:
        for r in _scoped(db.query(MergeRequestRow), user, None).filter(MergeRequestRow.status == "queued"):
            r.status = "paused"
        db.commit()
    return _queue_state(user, body.project)


@app.post("/api/queue/resume")
def queue_resume(body: QueueScope, request: Request) -> dict:
    user = me(request)
    workspace.set_queue_paused(user.id, False)
    with session() as db:
        parked = [r.id for r in _scoped(db.query(MergeRequestRow), user, None).filter(MergeRequestRow.status == "paused")]
    for mr_id in parked:
        jobs.enqueue(mr_id, user.id)
    return _queue_state(user, body.project)


@app.post("/api/mrs/reanalyze")
def reanalyze_all(body: QueueScope, request: Request) -> dict:
    """Analyse every merge request in the current project again (those already waiting or running are left alone)."""
    user = me(request)
    with session() as db:
        ids = [r.id for r in _scoped(db.query(MergeRequestRow), user, body.project)
               .filter(MergeRequestRow.status.notin_(("queued", "analyzing")))]
    ids = ids[:_demo_allowance(user, len(ids))]
    for mr_id in ids:
        jobs.enqueue(mr_id, user.id)
    return {**_queue_state(user, body.project), "requeued": len(ids)}


class ResetIn(BaseModel):
    confirm: str


@app.post("/api/account/reset")
def reset_workspace(body: ResetIn, request: Request) -> dict:
    """Delete everything in the caller's workspace and start fresh: connected repositories, their pull requests
    and stored bundles, the caller's reviews, LLM and GitHub settings (keys included). The account itself and the
    shared demo test set stay."""
    if body.confirm.strip().upper() != "RESET":
        raise HTTPException(400, 'Type RESET to confirm.')
    user = me(request)
    bundles_root = (settings.data_dir / "bundles").resolve()
    with session() as db:
        mrs = db.query(MergeRequestRow).filter(MergeRequestRow.owner_id == user.id).all()
        mr_ids = [m.id for m in mrs]
        paths = [Path(m.bundle_path) for m in mrs]
        if mr_ids:
            db.query(EmbeddingRow).filter(EmbeddingRow.mr_id.in_(mr_ids)).delete(synchronize_session=False)
            db.query(ReviewRow).filter(ReviewRow.mr_id.in_(mr_ids)).delete(synchronize_session=False)
            db.query(CommitCommentRow).filter(CommitCommentRow.mr_id.in_(mr_ids)).delete(synchronize_session=False)
        reviews = db.query(ReviewRow).filter(ReviewRow.user_id == user.id).delete(synchronize_session=False)
        db.query(CommitCommentRow).filter(CommitCommentRow.user_id == user.id).delete(synchronize_session=False)
        repo_keys = [workspace.project_llm_key(f"repo:{r.id}") for r in db.query(RepoRow).filter(RepoRow.owner_id == user.id)]
        repos = db.query(RepoRow).filter(RepoRow.owner_id == user.id).delete(synchronize_session=False)
        own_keys = [*repo_keys, workspace.user_llm_key(user.id)]
        db.query(LLMQualificationRow).filter(LLMQualificationRow.config_key.in_(own_keys)).delete(synchronize_session=False)
        for key in repo_keys:
            row = db.get(SettingRow, key)
            if row is not None:
                db.delete(row)
        db.query(MergeRequestRow).filter(MergeRequestRow.owner_id == user.id).delete(synchronize_session=False)
        for key in (f"llm:{user.id}", f"github:{user.id}"):
            row = db.get(SettingRow, key)
            if row is not None:
                db.delete(row)
        db.commit()
    for path in paths:  # only bundles this server downloaded, never the shared demo set
        try:
            resolved = path.resolve()
            if resolved.is_relative_to(bundles_root) and resolved != bundles_root:
                shutil.rmtree(resolved, ignore_errors=True)
        except OSError:
            pass
    return {"merge_requests": len(mr_ids), "repositories": repos, "reviews": reviews}


def _start_sync(repo_id: int) -> None:
    from .github import sync_repo

    def run():
        try:
            sync_repo(repo_id, jobs.enqueue)
        except Exception:  # noqa: BLE001 - stored on the repo row
            pass

    threading.Thread(target=run, daemon=True).start()


@app.post("/api/repos/{repo_id}/sync")
def sync_now(repo_id: int, request: Request) -> dict:
    with session() as db:
        _own_repo(db, repo_id, me(request))
    _start_sync(repo_id)
    return {"status": "syncing"}


# --------------------------------------------------------------------------- evaluation
@app.get("/api/eval")
def get_eval() -> dict:
    path = settings.eval_dir / "latest.json"
    if not path.exists():
        raise HTTPException(404, "no evaluation yet; run `spectract evaluate`")
    data = json.loads(path.read_text())
    data.pop("markdown", None)
    from .evaluation import normalize_result
    from .recommend import recommend

    data = normalize_result(data)
    data["recommendation"] = recommend(data.get("scores", {}), data.get("profiles", []))
    return data


@app.get("/api/eval/live")
def get_live_eval(request: Request, project: str | None = None) -> dict:
    """Evaluation on the user's own analysed pull requests that have a human-confirmed answer key."""
    from .evaluation import live_evaluation

    user = me(request)
    with session() as db:
        rows = _scoped(db.query(MergeRequestRow), user, project).filter(
            MergeRequestRow.truth_status == "confirmed", MergeRequestRow.report_json.isnot(None)).all()
        items = [{"id": r.id, "title": r.title, "report_json": r.report_json, "bundle_path": r.bundle_path,
                  "truth": json.loads(r.truth_json)} for r in rows]
        pending = _scoped(db.query(MergeRequestRow), user, project).filter(
            MergeRequestRow.truth_status == "proposed").count()
        unlabelled = _scoped(db.query(MergeRequestRow), user, project).filter(
            MergeRequestRow.status == "done", MergeRequestRow.truth_status.is_(None),
            MergeRequestRow.owner_id == user.id).count()
    return {**live_evaluation(items), "proposed_waiting": pending, "unlabelled": unlabelled}


# --------------------------------------------------------------------------- the UI (single-service deploy)
@app.get("/pitch", include_in_schema=False)
def pitch():
    """The public, interactive project presentation (frontend/public/pitch/index.html)."""
    from fastapi.responses import FileResponse

    page = settings.static_dir / "pitch" / "index.html"
    if not page.exists():
        raise HTTPException(404, "presentation not built")
    return FileResponse(page, media_type="text/html")


if settings.static_dir.is_dir() and (settings.static_dir / "index.html").exists():
    app.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="ui")
