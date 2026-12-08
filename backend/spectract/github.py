"""GitHub integration: pull open pull requests of connected repositories and turn each into a bundle.

Per repository, an optional `.spectract.yml` on the *base* branch configures where things are. It is read from
the base branch on purpose, so a pull request cannot change how it is checked (e.g. delete regression tests):

    src_dir: src                  # Python sources
    tests_dir: tests              # the agent's tests
    specs_dir: specs              # Spec Kit feature folders: specs/<feature>/{spec,plan,tasks}.md
    requirements: requirements.md # file name inside the feature folder, or "pr_body"
    regression: tests/regression  # tests of earlier requirements, taken from the base branch
"""

from __future__ import annotations

import io
import re
import shutil
import tarfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

import httpx
import yaml

from .config import settings
from .db import MergeRequestRow, RepoRow, session

API = "https://api.github.com"
MAX_TARBALL_BYTES = 80 * 1024 * 1024
MAX_PRS_PER_SYNC = 20  # most recently updated first; keeps unauthenticated use inside GitHub's 60 requests/hour
DEFAULT_CONFIG = {"src_dir": "src", "tests_dir": "tests", "specs_dir": "specs", "requirements": "requirements.md",
                  "regression": None}
REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, token: str | None):
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "spectract"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.http = httpx.Client(base_url=API, headers=headers, timeout=60, follow_redirects=True)

    def _get(self, path: str, **params) -> httpx.Response:
        resp = self.http.get(path, params=params or None)
        if resp.status_code == 404:
            raise GitHubError(f"not found (or no access): {path}")
        if resp.status_code in (401, 403):
            msg = resp.json().get("message", "") if resp.headers.get("content-type", "").startswith("application/json") else ""
            raise GitHubError(f"GitHub refused the request ({resp.status_code}): {msg or 'check the token'}")
        resp.raise_for_status()
        return resp

    def repo(self, full_name: str) -> dict:
        return self._get(f"/repos/{full_name}").json()

    def user_repos(self) -> list[dict]:
        """Repositories the token can see (own, collaborator, organisation), most recently pushed first."""
        repos: list[dict] = []
        for page in range(1, 4):
            batch = self._get("/user/repos", per_page=100, page=page, sort="pushed",
                              affiliation="owner,collaborator,organization_member").json()
            repos += batch
            if len(batch) < 100:
                break
        return repos

    def search_repos(self, query: str) -> list[dict]:
        return self._get("/search/repositories", q=query, per_page=8).json().get("items", [])

    def open_pulls(self, full_name: str) -> list[dict]:
        pulls: list[dict] = []
        for page in range(1, 5):  # up to 400 open pull requests
            batch = self._get(f"/repos/{full_name}/pulls", state="open", per_page=100, page=page,
                              sort="updated", direction="desc").json()
            pulls += batch
            if len(batch) < 100:
                break
        return pulls

    def pull_files(self, full_name: str, number: int) -> list[str]:
        files: list[str] = []
        for page in range(1, 6):
            batch = self._get(f"/repos/{full_name}/pulls/{number}/files", per_page=100, page=page).json()
            files += [f["filename"] for f in batch]
            if len(batch) < 100:
                break
        return files

    def file(self, full_name: str, path: str, ref: str) -> str | None:
        resp = self.http.get(f"/repos/{full_name}/contents/{path}", params={"ref": ref},
                             headers={"Accept": "application/vnd.github.raw+json"})
        return resp.text if resp.status_code == 200 else None

    def download(self, full_name: str, sha: str, target: Path) -> None:
        with self.http.stream("GET", f"/repos/{full_name}/tarball/{sha}") as resp:
            if resp.status_code != 200:
                raise GitHubError(f"could not download {full_name}@{sha[:7]} ({resp.status_code})")
            buf = io.BytesIO()
            for chunk in resp.iter_bytes():
                buf.write(chunk)
                if buf.tell() > MAX_TARBALL_BYTES:
                    raise GitHubError(f"{full_name}@{sha[:7]} is larger than {MAX_TARBALL_BYTES // 2**20} MB")
        buf.seek(0)
        target.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=buf, mode="r:gz") as tar:
            members = []
            for m in tar.getmembers():
                parts = PurePosixPath(m.name).parts
                if len(parts) < 2 or not (m.isfile() or m.isdir()):
                    continue  # drop the "<owner>-<repo>-<sha>/" top folder, links and devices
                m.name = str(PurePosixPath(*parts[1:]))
                members.append(m)
            tar.extractall(target, members=members, filter="data")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def bundle_id(full_name: str, number: int, owner_id: int | None = None) -> str:
    owner = f"u{owner_id}__" if owner_id is not None else ""
    return f"gh__{owner}{full_name.replace('/', '__')}__pr{number}"


def _feature_dir(changed: list[str], specs_dir: str, head_root: Path) -> str | None:
    """The Spec Kit feature folder this PR works on: the one whose spec/plan/tasks it changes."""
    pattern = re.compile(rf"^{re.escape(specs_dir.strip('/'))}/([^/]+)/(spec|plan|tasks)\.md$")
    hits = [pattern.match(p) for p in changed]
    folders = sorted({f"{specs_dir.strip('/')}/{m.group(1)}" for m in hits if m})
    if folders:
        return folders[-1]
    root = head_root / specs_dir
    if root.is_dir():
        candidates = sorted(p for p in root.iterdir() if (p / "spec.md").exists())
        if candidates:
            return str(candidates[-1].relative_to(head_root))
    return None


def build_pr_bundle(gh: GitHub, full_name: str, pr: dict, owner_id: int | None = None) -> Path:
    number = pr["number"]
    base_sha, head_sha = pr["base"]["sha"], pr["head"]["sha"]
    head_repo = (pr["head"].get("repo") or {}).get("full_name") or full_name
    out = settings.data_dir / "bundles" / bundle_id(full_name, number, owner_id)
    tmp = out.with_name(out.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        raw_cfg = gh.file(full_name, ".spectract.yml", base_sha)
        cfg = {**DEFAULT_CONFIG, **(yaml.safe_load(raw_cfg) or {} if raw_cfg else {})}
        gh.download(full_name, base_sha, tmp / "base")
        gh.download(head_repo, head_sha, tmp / "repo")
        changed = gh.pull_files(full_name, number)
        feature = _feature_dir(changed, str(cfg["specs_dir"]), tmp / "repo")
        if feature:
            for name in ("spec.md", "plan.md", "tasks.md"):
                src = tmp / "repo" / feature / name
                if src.exists():
                    shutil.copy(src, tmp / name)
        body = pr.get("body") or ""
        requirements = None
        if cfg["requirements"] == "pr_body" or re.search(r"\bBR-\d+\b", body):
            requirements = body
        elif feature and (tmp / "repo" / feature / str(cfg["requirements"])).exists():
            requirements = (tmp / "repo" / feature / str(cfg["requirements"])).read_text()
        elif (tmp / "base" / str(cfg["requirements"])).exists():
            requirements = (tmp / "base" / str(cfg["requirements"])).read_text()
        if requirements:
            (tmp / "requirements.md").write_text(requirements)
        if cfg.get("regression") and (tmp / "base" / cfg["regression"]).is_dir():
            shutil.copytree(tmp / "base" / cfg["regression"], tmp / "regression")
        (tmp / "mr.md").write_text(f"# {pr.get('title', '')}\n\n{body}")
        meta = {
            "id": bundle_id(full_name, number, owner_id), "title": f"#{number} {pr.get('title', '')}",
            "src_dir": cfg["src_dir"], "tests_dir": cfg["tests_dir"], "spec_dir": feature or cfg["specs_dir"],
            "source": {"github": full_name, "pr": number, "url": pr.get("html_url"), "base": base_sha, "head": head_sha,
                       "author": (pr.get("user") or {}).get("login")},
        }
        (tmp / "mr.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
        shutil.rmtree(out, ignore_errors=True)
        tmp.rename(out)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return out


def sync_repo(repo_id: int, enqueue) -> dict:
    """Pull the open PRs of one repository; new or updated heads are bundled and queued for analysis."""
    from .workspace import github_token

    with session() as db:
        repo = db.get(RepoRow, repo_id)
        if repo is None:
            raise GitHubError("unknown repository")
        full_name, include_forks, owner_id = repo.full_name, repo.include_forks, repo.owner_id
    gh = GitHub(github_token(owner_id))
    added = updated = skipped = 0
    errors: list[str] = []
    try:
        pulls = gh.open_pulls(full_name)
        open_ids = {bundle_id(full_name, pr["number"], owner_id) for pr in pulls}
        def _is_fork(pr: dict) -> bool:
            return (pr["head"].get("repo") or {}).get("full_name") not in (None, full_name)

        eligible = [pr for pr in pulls if include_forks or not _is_fork(pr)]
        skipped = len(pulls) - len(eligible)
        with session() as db:
            known = {m.id: m.head_sha for m in db.query(MergeRequestRow).filter(
                MergeRequestRow.repo == full_name, MergeRequestRow.owner_id == owner_id)}
        # Only new or updated pull requests count against the per-sync cap; the rest follow on the next sync.
        todo = [pr for pr in eligible if known.get(bundle_id(full_name, pr["number"], owner_id)) != pr["head"]["sha"]]
        for pr in todo[:MAX_PRS_PER_SYNC]:
            mr_id = bundle_id(full_name, pr["number"], owner_id)
            try:
                path = build_pr_bundle(gh, full_name, pr, owner_id)
            except Exception as exc:  # noqa: BLE001 - one bad PR must not stop the others
                errors.append(f"#{pr['number']}: {exc}")
                continue
            with session() as db:
                row = db.get(MergeRequestRow, mr_id)
                if row is None:
                    row = MergeRequestRow(id=mr_id, title="", bundle_path=str(path))
                    db.add(row)
                    added += 1
                else:
                    updated += 1
                row.title = f"#{pr['number']} {pr.get('title', '')}"
                row.bundle_path, row.source, row.repo, row.owner_id = str(path), "github", full_name, owner_id
                row.pr_number, row.pr_url, row.head_sha, row.pr_state = pr["number"], pr.get("html_url"), pr["head"]["sha"], "open"
                row.status, row.report_json, row.error = "queued", None, None
                row.truth_json, row.truth_status = None, None  # new commits: the old answer key no longer applies
                db.commit()
            enqueue(mr_id, owner_id)
        opened = {bundle_id(full_name, pr["number"], owner_id): _parse_time(pr.get("created_at")) for pr in pulls}
        with session() as db:
            for row in db.query(MergeRequestRow).filter(MergeRequestRow.repo == full_name,
                                                        MergeRequestRow.owner_id == owner_id).all():
                if row.id not in open_ids and row.pr_state == "open":
                    row.pr_state = "closed"
                if row.pr_created_at is None and opened.get(row.id) is not None:
                    row.pr_created_at = opened[row.id]
            repo = db.get(RepoRow, repo_id)
            repo.last_synced, repo.last_error = _now(), "; ".join(errors)[:2000] or None
            repo.skipped_forks = skipped
            db.commit()
    except Exception as exc:
        with session() as db:
            repo = db.get(RepoRow, repo_id)
            repo.last_synced, repo.last_error = _now(), str(exc)[:2000]
            db.commit()
        raise
    return {"open": len(pulls), "added": added, "updated": updated, "skipped_forks": skipped,
            "remaining": max(0, len(todo) - MAX_PRS_PER_SYNC), "errors": errors}


def _parse_time(value: str | None) -> datetime | None:
    """GitHub timestamps look like 2026-11-20T09:12:44Z."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
