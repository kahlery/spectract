"""FastAPI service: import merge requests, run the checks, serve analyses per profile, record review decisions."""

from __future__ import annotations

import csv
import hmac
import io
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .bundle import load_bundle
from .config import settings
from . import jobs, workspace
from .db import MergeRequestRow, RepoRow, ReviewRow, init_db, search_embeddings, session
from .decision import decide, load_profiles
from .linking import embedder
from .llm.base import build_client, get_llm
from .models import CheckReport


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    jobs.start_background()
    yield


app = FastAPI(title="Spectract", version=__version__, lifespan=lifespan,
              description="Knowing what to judge and what to trust in AI-generated software.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_OPEN_PATHS = {"/api/health", "/api/auth/check"}


@app.middleware("http")
async def require_access_token(request: Request, call_next):
    """With SPECTRACT_ACCESS_TOKEN set, the API needs that token. The UI itself (static files) stays public."""
    token = settings.access_token
    path = request.url.path
    if token and path.startswith("/api/") and path not in _OPEN_PATHS and request.method != "OPTIONS":
        sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(sent.encode(), token.encode()):
            return JSONResponse({"detail": "access token required"}, status_code=401)
    return await call_next(request)


@app.get("/api/auth/check")
def auth_check(request: Request) -> dict:
    token = settings.access_token
    sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    return {"required": bool(token), "ok": (not token) or hmac.compare_digest(sent.encode(), token.encode())}


# --------------------------------------------------------------------------- meta
@app.get("/api/health")
def health() -> dict:
    llm = None
    try:
        llm = get_llm()
    except Exception:  # noqa: BLE001
        pass
    return {"status": "ok", "version": __version__, "database": settings.database_url.split(":")[0],
            "llm": f"{llm.name}:{llm.check_model}" if llm else "none", "auth_required": bool(settings.access_token)}


@app.get("/api/profiles")
def profiles() -> dict:
    return load_profiles()


# --------------------------------------------------------------------------- merge requests
class ImportRequest(BaseModel):
    path: str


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
def import_bundle(req: ImportRequest) -> dict:
    path = Path(req.path).expanduser().resolve()
    if not (path / "mr.yaml").exists() and not (path / "spec.md").exists():
        raise HTTPException(400, f"{path} is not a merge-request bundle")
    row = _import(path)
    jobs.enqueue(row.id)
    return {"id": row.id}


@app.post("/api/dataset/import")
def import_dataset(analyze_all: bool = True) -> dict:
    if not settings.dataset_dir.is_dir():
        raise HTTPException(404, f"dataset not found at {settings.dataset_dir}; run dataset/build_dataset.py")
    ids = []
    for path in sorted(p for p in settings.dataset_dir.iterdir() if (p / "mr.yaml").exists()):
        ids.append(_import(path).id)
    if analyze_all:
        for i in ids:
            with session() as db:
                done = db.get(MergeRequestRow, i).status == "done"
            if not done:
                jobs.enqueue(i)
    return {"imported": len(ids), "ids": ids}


@app.post("/api/mrs/{mr_id}/analyze")
def analyze_mr(mr_id: str) -> dict:
    with session() as db:
        if db.get(MergeRequestRow, mr_id) is None:
            raise HTTPException(404, "unknown merge request")
    jobs.enqueue(mr_id)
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


LOCAL_PROJECT = "local"


def _project_filter(query, project: str | None):
    if not project or project == "all":
        return query
    if project == LOCAL_PROJECT:
        return query.filter((MergeRequestRow.source.is_(None)) | (MergeRequestRow.source != "github"))
    return query.filter(MergeRequestRow.repo == project)


@app.get("/api/projects")
def list_projects() -> list[dict]:
    """A project is either a connected GitHub repository or the local workspace (demo test set + imported bundles)."""
    with session() as db:
        mrs = db.query(MergeRequestRow).all()
        repos = db.query(RepoRow).order_by(RepoRow.full_name).all()
        local = [m for m in mrs if (m.source or "local") != "github"]
        out = [{"id": LOCAL_PROJECT, "name": "Demo & local bundles", "kind": "local", "merge_requests": len(local),
                "analysed": sum(m.status == "done" for m in local)}]
        for r in repos:
            own = [m for m in mrs if m.repo == r.full_name]
            out.append({"id": r.full_name, "name": r.full_name, "kind": "github", "repo_id": r.id,
                        "merge_requests": sum(m.pr_state == "open" for m in own), "analysed": sum(m.status == "done" for m in own),
                        "enabled": r.enabled, "last_synced": r.last_synced, "last_error": r.last_error,
                        "skipped_forks": r.skipped_forks or 0, "include_forks": r.include_forks})
        return out


@app.get("/api/mrs")
def list_mrs(project: str | None = None) -> list[dict]:
    with session() as db:
        rows = _project_filter(db.query(MergeRequestRow), project).order_by(MergeRequestRow.id).all()
        reviews = {}
        for r in db.query(ReviewRow).all():
            reviews[r.mr_id] = reviews.get(r.mr_id, 0) + 1
        rows.sort(key=lambda r: (r.source != "github", -(r.created_at.timestamp() if r.created_at else 0), r.id))
        return [{"id": r.id, "title": r.title, "status": r.status, "error": r.error,
                 "analyzed_at": r.analyzed_at, "counts": _counts(r.report_json), "reviews": reviews.get(r.id, 0),
                 **_source(r)} for r in rows]


def _source(r: MergeRequestRow) -> dict:
    return {"source": r.source or "local", "repo": r.repo, "pr_number": r.pr_number, "pr_url": r.pr_url,
            "pr_state": r.pr_state, "head_sha": r.head_sha}


def _report(mr_id: str) -> tuple[MergeRequestRow, CheckReport]:
    with session() as db:
        row = db.get(MergeRequestRow, mr_id)
    if row is None:
        raise HTTPException(404, "unknown merge request")
    if not row.report_json:
        raise HTTPException(409, f"merge request is {row.status}")
    return row, CheckReport.model_validate_json(row.report_json)


@app.get("/api/mrs/{mr_id}")
def get_mr(mr_id: str, profile: str = "balanced") -> dict:
    if profile not in load_profiles():
        raise HTTPException(400, "unknown profile")
    with session() as db:
        row = db.get(MergeRequestRow, mr_id)
    if row is None:
        raise HTTPException(404, "unknown merge request")
    analysis = None
    if row.report_json:
        analysis = decide(CheckReport.model_validate_json(row.report_json), profile).model_dump(mode="json")
    return {"id": row.id, "title": row.title, "status": row.status, "error": row.error, "analysis": analysis,
            **_source(row)}


@app.get("/api/mrs/{mr_id}/artifacts")
def get_artifacts(mr_id: str) -> dict:
    with session() as db:
        row = db.get(MergeRequestRow, mr_id)
    if row is None:
        raise HTTPException(404, "unknown merge request")
    b = load_bundle(row.bundle_path)
    files = {}
    for p in b.changed_files():
        files[p] = {"head": b.repo_files.get(p), "base": (b.base_files or {}).get(p), "diff": b.unified_diff(p),
                    "kind": "test" if b.is_test_file(p) else "doc" if b.is_doc_file(p) else "source"}
    return {"texts": b.texts, "files": files, "agent_report": b.meta.get("agent_report"),
            "regression_tests": sorted(b.regression_files)}


@app.get("/api/mrs/{mr_id}/search")
def search(mr_id: str, q: str, k: int = 8) -> list[dict]:
    with session() as db:
        return search_embeddings(db, mr_id, embedder().embed(q), k)


# --------------------------------------------------------------------------- reviews (KPI 5)
class ArtifactDecision(BaseModel):
    decision: Literal["approve", "reject", "skipped"]
    note: str = ""
    seconds: float = 0


class ReviewIn(BaseModel):
    reviewer: str = Field(min_length=1)
    mode: Literal["with_spectract", "without_spectract"]
    profile: str = "balanced"
    merge_decision: Literal["approve", "request_changes"]
    decisions: dict[str, ArtifactDecision]
    defects_found: str = ""
    seconds: float


@app.post("/api/mrs/{mr_id}/reviews")
def add_review(mr_id: str, review: ReviewIn) -> dict:
    with session() as db:
        if db.get(MergeRequestRow, mr_id) is None:
            raise HTTPException(404, "unknown merge request")
        row = ReviewRow(mr_id=mr_id, reviewer=review.reviewer, mode=review.mode, profile=review.profile,
                        merge_decision=review.merge_decision,
                        decisions={k: v.model_dump() for k, v in review.decisions.items()},
                        defects_found=review.defects_found, seconds=review.seconds)
        db.add(row)
        db.commit()
        return {"id": row.id}


@app.get("/api/mrs/{mr_id}/reviews")
def list_reviews(mr_id: str) -> list[dict]:
    with session() as db:
        rows = db.query(ReviewRow).filter(ReviewRow.mr_id == mr_id).order_by(ReviewRow.created_at).all()
        return [_review_dict(r) for r in rows]


def _review_dict(r: ReviewRow) -> dict:
    return {"id": r.id, "mr_id": r.mr_id, "reviewer": r.reviewer, "mode": r.mode, "profile": r.profile,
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
def export_reviews() -> str:
    """Anonymised review-test results joined with the planted-defect answer key (if available)."""
    import yaml

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["review_id", "mr_id", "reviewer_hash", "mode", "profile", "merge_decision", "seconds",
                     "defective_artifacts", "rejected_artifacts", "defects_found_by_reviewer", "all_defects_rejected"])
    with session() as db:
        rows = db.query(ReviewRow).order_by(ReviewRow.id).all()
        mrs = {m.id: m for m in db.query(MergeRequestRow).all()}
    import hashlib

    for r in rows:
        truth_file = Path(mrs[r.mr_id].bundle_path) / "ground_truth.yaml" if r.mr_id in mrs else None
        defective = yaml.safe_load(truth_file.read_text())["defective"] if truth_file and truth_file.exists() else []
        rejected = sorted(a for a, d in r.decisions.items() if d.get("decision") == "reject")
        writer.writerow([r.id, r.mr_id, hashlib.sha256(r.reviewer.encode()).hexdigest()[:10], r.mode, r.profile,
                         r.merge_decision, round(r.seconds, 1), ";".join(defective), ";".join(rejected),
                         r.defects_found.replace("\n", " "), all(a in rejected for a in defective)])
    return out.getvalue()


# --------------------------------------------------------------------------- settings (bring your own key)
class LLMSettingsIn(BaseModel):
    enabled: bool
    provider: Literal["openrouter", "anthropic"]
    check_model: str | None = None
    link_model: str | None = None
    api_key: str | None = None  # None keeps the stored key, "" removes it


class LLMTestIn(BaseModel):
    provider: Literal["openrouter", "anthropic"] | None = None
    api_key: str | None = None
    check_model: str | None = None


class GitHubSettingsIn(BaseModel):
    token: str | None = None


@app.get("/api/settings")
def get_settings() -> dict:
    return {"llm": workspace.llm_settings_public(), "github": workspace.github_settings_public()}


@app.put("/api/settings/llm")
def put_llm_settings(body: LLMSettingsIn) -> dict:
    workspace.save_llm_settings(body.enabled, body.provider, body.check_model, body.link_model, body.api_key)
    return workspace.llm_settings_public()


@app.post("/api/settings/llm/test")
def test_llm(body: LLMTestIn) -> dict:
    """One tiny structured call with the given (or stored) key, so the user knows the key and model work."""
    stored = workspace.llm_config() or {}
    provider = body.provider or stored.get("provider") or "openrouter"
    key = body.api_key or (stored.get("api_key") if stored.get("provider") == provider else None)
    if not key:
        raise HTTPException(400, "no API key given or stored for this provider")
    defaults = workspace.LLM_PROVIDERS[provider]
    model = body.check_model or (stored.get("check_model") if stored.get("provider") == provider else None) \
        or defaults["check_model"]
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
              "additionalProperties": False}
    try:
        client = build_client(provider, key, model, model)
        result = client.structured("Reply with ok=true.", "Connectivity check.", schema, model, purpose="key_test")
    except Exception as exc:  # noqa: BLE001 - shown to the user
        return {"ok": False, "error": str(exc)[:400]}
    return {"ok": bool(result.get("ok")), "model": model}


@app.put("/api/settings/github")
def put_github_settings(body: GitHubSettingsIn) -> dict:
    workspace.save_github_token(body.token)
    return workspace.github_settings_public()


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


@app.get("/api/repos")
def list_repos() -> list[dict]:
    with session() as db:
        counts: dict[str, int] = {}
        for m in db.query(MergeRequestRow).filter(MergeRequestRow.source == "github", MergeRequestRow.pr_state == "open"):
            counts[m.repo] = counts.get(m.repo, 0) + 1
        return [_repo_dict(r, counts) for r in db.query(RepoRow).order_by(RepoRow.full_name).all()]


@app.post("/api/repos")
def add_repo(body: RepoIn) -> dict:
    from .github import REPO_NAME, GitHub, GitHubError

    name = body.full_name.strip().removeprefix("https://github.com/").strip("/")
    if not REPO_NAME.match(name):
        raise HTTPException(400, "use the form owner/repository")
    try:
        info = GitHub(workspace.github_token()).repo(name)
    except GitHubError as exc:
        raise HTTPException(400, str(exc)) from exc
    name = info["full_name"]
    with session() as db:
        if db.query(RepoRow).filter(RepoRow.full_name == name).first():
            raise HTTPException(409, "repository already connected")
        row = RepoRow(full_name=name, include_forks=body.include_forks)
        db.add(row)
        db.commit()
        repo_id = row.id
    _start_sync(repo_id)
    with session() as db:
        return _repo_dict(db.get(RepoRow, repo_id), {})


@app.patch("/api/repos/{repo_id}")
def patch_repo(repo_id: int, body: RepoPatch) -> dict:
    with session() as db:
        row = db.get(RepoRow, repo_id)
        if row is None:
            raise HTTPException(404, "unknown repository")
        if body.enabled is not None:
            row.enabled = body.enabled
        if body.include_forks is not None:
            row.include_forks = body.include_forks
        db.commit()
        return _repo_dict(row, {})


@app.delete("/api/repos/{repo_id}")
def delete_repo(repo_id: int) -> dict:
    with session() as db:
        row = db.get(RepoRow, repo_id)
        if row is None:
            raise HTTPException(404, "unknown repository")
        db.delete(row)
        db.commit()
    return {"deleted": repo_id}


def _start_sync(repo_id: int) -> None:
    from .github import sync_repo

    def run():
        try:
            sync_repo(repo_id, jobs.enqueue)
        except Exception:  # noqa: BLE001 - stored on the repo row
            pass

    threading.Thread(target=run, daemon=True).start()


@app.post("/api/repos/{repo_id}/sync")
def sync_now(repo_id: int) -> dict:
    with session() as db:
        if db.get(RepoRow, repo_id) is None:
            raise HTTPException(404, "unknown repository")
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
    return data


# --------------------------------------------------------------------------- the UI (single-service deploy)
if settings.static_dir.is_dir() and (settings.static_dir / "index.html").exists():
    app.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="ui")
