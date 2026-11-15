"""Background work: an analysis queue and the GitHub poller."""

from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime, timezone

from .config import settings
from .db import MergeRequestRow, RepoRow, session, store_embeddings

log = logging.getLogger("spectract.jobs")
_queue: "queue.Queue[str]" = queue.Queue()
_queued: set[str] = set()
_lock = threading.Lock()
_started = False
ANALYSIS_WORKERS = 2


def enqueue(mr_id: str) -> None:
    with _lock:
        if mr_id in _queued:
            return
        _queued.add(mr_id)
    with session() as db:
        row = db.get(MergeRequestRow, mr_id)
        if row is not None and row.status != "analyzing":
            row.status = "queued"
            db.commit()
    _queue.put(mr_id)


def run_analysis(mr_id: str) -> None:
    from .bundle import load_bundle
    from .linking import all_units, embedder
    from .pipeline import analyze

    with session() as db:
        row = db.get(MergeRequestRow, mr_id)
        if row is None:
            return
        row.status, row.error = "analyzing", None
        db.commit()
        path = row.bundle_path
    try:
        report = analyze(path)  # LLM settings come from the workspace (UI), see llm.get_llm
        bundle = load_bundle(path)
        units = all_units(bundle)
        emb = embedder()
        with session() as db:
            store_embeddings(db, mr_id, units, [emb.embed(u.text) for u in units])
            row = db.get(MergeRequestRow, mr_id)
            row.report_json = report.model_dump_json()
            row.status, row.analyzed_at = "done", datetime.now(timezone.utc)
            db.commit()
    except Exception as exc:  # noqa: BLE001 - surfaced in the UI
        log.exception("analysis of %s failed", mr_id)
        with session() as db:
            row = db.get(MergeRequestRow, mr_id)
            if row is not None:
                row.status, row.error = "error", f"{type(exc).__name__}: {exc}"[:2000]
                db.commit()


def _worker() -> None:
    while True:
        mr_id = _queue.get()
        with _lock:
            _queued.discard(mr_id)
        try:
            run_analysis(mr_id)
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
            except Exception:  # noqa: BLE001 - recorded on the repo row
                log.warning("GitHub sync of repo %s failed", repo_id, exc_info=True)


def start_background() -> None:
    global _started
    if _started:
        return
    _started = True
    for _ in range(ANALYSIS_WORKERS):
        threading.Thread(target=_worker, daemon=True, name="spectract-analysis").start()
    # Re-queue work interrupted by a restart.
    with session() as db:
        stale = [r.id for r in db.query(MergeRequestRow).filter(MergeRequestRow.status.in_(("queued", "analyzing", "imported")))]
    for mr_id in stale:
        enqueue(mr_id)
    if settings.github_poll_seconds > 0:
        threading.Thread(target=_poller, daemon=True, name="spectract-github-poller").start()
