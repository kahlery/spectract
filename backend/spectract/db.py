"""Persistence: merge requests, check reports, review decisions and artifact embeddings.

PostgreSQL + pgvector in deployment (docker compose); SQLite for local development and tests.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    inspect,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import settings
from .linking import DIM

IS_POSTGRES = settings.database_url.startswith(("postgresql", "postgres"))

if IS_POSTGRES:
    try:
        from pgvector.sqlalchemy import Vector

        VectorType = Vector(DIM)
        HAS_PGVECTOR = True
    except ImportError:  # pragma: no cover
        VectorType = JSON
        HAS_PGVECTOR = False
else:
    VectorType = JSON
    HAS_PGVECTOR = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class MergeRequestRow(Base):
    __tablename__ = "merge_requests"
    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    title: Mapped[str] = mapped_column(String(500))
    bundle_path: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="imported")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="local")  # local | github
    repo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pr_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    head_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pr_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    pr_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # opened on GitHub
    # answer key for the evaluation: proposed by an LLM, confirmed by a human (only confirmed keys are scored)
    truth_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    truth_status: Mapped[str | None] = mapped_column(String(20), nullable=True)  # proposed | confirmed
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # None = shared demo
    # which LLM configuration the last analysis used (JSON: scope project|user, provider, model); no secrets
    llm_source: Mapped[str | None] = mapped_column(Text, nullable=True)


class SettingRow(Base):
    """Settings ("llm:<user id>", "llm:project:<project>", "github:<user id>"). Secret values are stored encrypted."""

    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    # extra HTTP headers of a custom LLM endpoint (encrypted JSON object), e.g. a gateway's api-key
    secret_headers: Mapped[str | None] = mapped_column(Text, nullable=True)


class LLMQualificationRow(Base):
    """A model qualification run: one LLM configuration on a fixed slice of the planted-defect set."""

    __tablename__ = "llm_qualifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    config_key: Mapped[str] = mapped_column(String(100), index=True)  # the SettingRow key it qualified
    fingerprint: Mapped[str] = mapped_column(String(32))  # provider, endpoint, models, JSON mode at the time
    model: Mapped[str | None] = mapped_column(String(300), nullable=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | done | error
    progress: Mapped[dict] = mapped_column(JSON, default=dict)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RepoRow(Base):
    """A GitHub repository whose pull requests Spectract pulls and analyses automatically."""

    __tablename__ = "repos"
    __table_args__ = (UniqueConstraint("owner_id", "full_name", name="uq_repos_owner_full_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    full_name: Mapped[str] = mapped_column(String(200))
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    include_forks: Mapped[bool] = mapped_column(Boolean, default=False)
    last_synced: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    skipped_forks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ReviewRow(Base):
    __tablename__ = "reviews"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mr_id: Mapped[str] = mapped_column(String(200), index=True)
    reviewer: Mapped[str] = mapped_column(String(200))
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    mode: Mapped[str] = mapped_column(String(30))  # with_spectract | without_spectract
    profile: Mapped[str] = mapped_column(String(30))
    merge_decision: Mapped[str] = mapped_column(String(20))  # approve | request_changes
    decisions: Mapped[dict] = mapped_column(JSON)  # artifact -> {decision, note, seconds}
    defects_found: Mapped[str] = mapped_column(Text, default="")
    seconds: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class CommitCommentRow(Base):
    """Commit or merge-request comments attached to a merge request and included in LLM analysis."""

    __tablename__ = "commit_comments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mr_id: Mapped[str] = mapped_column(String(200), index=True)
    author: Mapped[str] = mapped_column(String(200), default="")
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    commit_ref: Mapped[str] = mapped_column(String(100), default="")
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class UserRow(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(Text)  # "!" = no password (Google-only account)
    google_sub: Mapped[str | None] = mapped_column(String(255), nullable=True, unique=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SessionRow(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EmbeddingRow(Base):
    __tablename__ = "artifact_embeddings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mr_id: Mapped[str] = mapped_column(String(200), index=True)
    artifact: Mapped[str] = mapped_column(String(30))
    location: Mapped[str] = mapped_column(String(500))
    content: Mapped[str] = mapped_column(Text)
    embedding = mapped_column(VectorType)


engine = create_engine(settings.database_url, future=True, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    if IS_POSTGRES and HAS_PGVECTOR:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(engine)
    _add_missing_columns()
    _migrate_repo_uniqueness()


def _migrate_repo_uniqueness() -> None:
    """Repositories used to be unique globally; with accounts they are unique per owner."""
    if IS_POSTGRES:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE repos DROP CONSTRAINT IF EXISTS repos_full_name_key"))
            conn.execute(text(
                "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_repos_owner_full_name') "
                "THEN ALTER TABLE repos ADD CONSTRAINT uq_repos_owner_full_name UNIQUE (owner_id, full_name); END IF; END $$;"))


def _add_missing_columns() -> None:
    """Tiny forward-only migration: add columns that newer versions introduced to existing tables."""
    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing:
                continue
            ddl_type = column.type.compile(dialect=engine.dialect)
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {column.name} {ddl_type}'))


def session() -> Session:
    return SessionLocal()


def store_embeddings(db: Session, mr_id: str, units: list, vectors: list[list[float]]) -> None:
    db.query(EmbeddingRow).filter(EmbeddingRow.mr_id == mr_id).delete()
    for u, v in zip(units, vectors, strict=False):
        db.add(EmbeddingRow(mr_id=mr_id, artifact=u.artifact.value, location=u.location, content=u.text[:4000],
                            embedding=v))
    db.commit()


def search_embeddings(db: Session, mr_id: str, query: list[float], k: int = 8) -> list[dict]:
    if HAS_PGVECTOR:
        rows = db.execute(
            select(EmbeddingRow, EmbeddingRow.embedding.cosine_distance(query).label("d"))
            .where(EmbeddingRow.mr_id == mr_id).order_by("d").limit(k)
        ).all()
        return [{"artifact": r.artifact, "location": r.location, "content": r.content, "score": round(1 - d, 3)}
                for r, d in rows]
    rows = db.execute(select(EmbeddingRow).where(EmbeddingRow.mr_id == mr_id)).scalars().all()
    scored = []
    for r in rows:
        vec = r.embedding if isinstance(r.embedding, list) else json.loads(r.embedding)
        scored.append((sum(a * b for a, b in zip(query, vec, strict=False)), r))
    scored.sort(key=lambda x: -x[0])
    return [{"artifact": r.artifact, "location": r.location, "content": r.content, "score": round(s, 3)}
            for s, r in scored[:k]]
