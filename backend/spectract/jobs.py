"""Background work: an analysis queue and the GitHub poller."""

from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime, timezone

from .config import settings
from .db import CommitCommentRow, LLMQualificationRow, MergeRequestRow, RepoRow, session, store_embeddings

log = logging.getLogger("spectract.jobs")
_queue: "queue.Queue[tuple[str, int | None]]" = queue.Queue()
_queued: set[str] = set()
_lock = threading.Lock()
_started = False
ANALYSIS_WORKERS = 2


def enqueue(mr_id: str, user_id: int | None = None) -> None:
    """Queue an analysis. It uses the LLM settings of `user_id` (the requester), else of the merge request's owner."""
    with _lock:
        if mr_id in _queued:
            return
        _queued.add(mr_id)
    with session() as db:
        row = db.get(MergeRequestRow, mr_id)
        if row is not None and row.status != "analyzing":
            row.status = "queued"
            db.commit()
    _queue.put((mr_id, user_id))


def run_analysis(mr_id: str, user_id: int | None = None) -> None:
    import json

    from .bundle import load_bundle
    from .linking import all_units, embedder
    from .llm.base import get_llm_for_project
    from .pipeline import analyze
    from .workspace import project_key_for_mr, queue_paused

    with session() as db:
        row = db.get(MergeRequestRow, mr_id)
        if row is None:
            return
        llm_user = user_id if user_id is not None else row.owner_id
        if queue_paused(llm_user):
            # the user paused analysis: park it; Resume puts it back in the queue
            row.status, row.error = "paused", None
            db.commit()
            return
        row.status, row.error = "analyzing", None
        db.commit()
        path = row.bundle_path
        project_key = project_key_for_mr(row)
        comment_rows = db.query(CommitCommentRow).filter(CommitCommentRow.mr_id == mr_id) \
            .order_by(CommitCommentRow.created_at, CommitCommentRow.id).all()
        comments = [
            {"author": c.author, "commit_ref": c.commit_ref, "body": c.body}
            for c in comment_rows
        ]
    try:
        # the project's own LLM configuration if a member set one, else the user's
        llm, source = get_llm_for_project(project_key, llm_user)
    except Exception as exc:
        llm, source = None, {"scope": "error", "error": str(exc)[:300]}
    if llm is None:
        # Spectract is an LLM product: without a configured model there is no analysis.
        with session() as db:
            row = db.get(MergeRequestRow, mr_id)
            row.status = "needs_llm"
            row.error = (f"The configured LLM cannot be used: {source['error']}" if source.get("error") else
                         "Add your LLM API key in Settings (or a project LLM) to analyse this merge request.")
            db.commit()
        return
    try:
        analyze_kwargs = {"commit_comments": comments} if comments else {}
        report = analyze(path, llm=llm, execute_code=settings.execute_code, **analyze_kwargs)
        bundle = load_bundle(path)
        units = all_units(bundle)
        emb = embedder()
        with session() as db:
            store_embeddings(db, mr_id, units, [emb.embed(u.text) for u in units])
            row = db.get(MergeRequestRow, mr_id)
            row.report_json = report.model_dump_json()
            row.llm_source = json.dumps(source)
            row.status, row.analyzed_at = "done", datetime.now(timezone.utc)
            db.commit()
    except Exception as exc:
        log.exception("analysis of %s failed", mr_id)
        with session() as db:
            row = db.get(MergeRequestRow, mr_id)
            if row is not None:
                row.status, row.error = "error", f"{type(exc).__name__}: {exc}"[:2000]
                db.commit()


def _worker() -> None:
    while True:
        mr_id, user_id = _queue.get()
        with _lock:
            _queued.discard(mr_id)
        try:
            run_analysis(mr_id, user_id)
        finally:
            _queue.task_done()


def _poller() -> None:
    from .github import sync_repo

    while True:
        time.sleep(settings.github_poll_seconds)
        with session() as db:
            repo_ids = [r.id for r in db.query(RepoRow).filter(RepoRow.enabled.is_(True)).all()]
        for repo_id in repo_ids:
            try:
                sync_repo(repo_id, enqueue)
            except Exception:
                log.warning("GitHub sync of repo %s failed", repo_id, exc_info=True)


def start_background() -> None:
    global _started
    if _started:
        return
    _started = True
    for _ in range(ANALYSIS_WORKERS):
        threading.Thread(target=_worker, daemon=True, name="spectract-analysis").start()
    # Re-queue work interrupted by a restart; qualification runs cannot be resumed.
    with session() as db:
        for q in db.query(LLMQualificationRow).filter(LLMQualificationRow.status == "running"):
            q.status, q.error = "error", "interrupted by a server restart"
        db.commit()
        stale = [(r.id, r.owner_id) for r in db.query(MergeRequestRow).filter(
            MergeRequestRow.status.in_(("queued", "analyzing", "imported")), MergeRequestRow.owner_id.isnot(None))]
    for mr_id, owner in stale:
        enqueue(mr_id, owner)
    if settings.github_poll_seconds > 0:
        threading.Thread(target=_poller, daemon=True, name="spectract-github-poller").start()
