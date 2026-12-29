"""Database models and SQLite setup.

Everything is stored locally in ``<TRAGS_HOME>/data/trags.db``.  A single
local installation has a single local user; no accounts or roles exist.
Optional foreign keys point at local projects/documents/segments only.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker

from .config import AppPaths, resolve_home

Base = declarative_base()

STATUSES = ("untranslated", "pre_translated", "reviewed", "approved")
SEVERITIES = ("error", "warning", "info")


def utcnow() -> datetime:
    return datetime.utcnow()


def dumps_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def loads_json(value: Optional[str], default: Any = None) -> Any:
    if value is None or value == "":
        return default
    return json.loads(value)


class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    source_locale = Column(String(35), nullable=False, default="en")
    target_locale = Column(String(35), nullable=False, default="ar")
    arabic_profile_json = Column(Text, nullable=False)
    qa_thresholds_json = Column(Text, nullable=False)
    client = Column(String(120), nullable=False, default="", server_default="")
    domain = Column(String(120), nullable=False, default="", server_default="")
    offline_locked = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    documents = relationship("Document", back_populates="project", cascade="all, delete-orphan")


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("project_id", "sha256", name="uq_document_project_sha"),
    )

    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    filename = Column(String(500), nullable=False)
    format_label = Column(String(100), nullable=False)
    vendor = Column(String(50), nullable=False, default="standard")
    xliff_version = Column(String(20), nullable=False)
    root_version = Column(String(40), nullable=True)
    source_locale = Column(String(35), nullable=True)
    target_locale = Column(String(35), nullable=True)
    original_attr = Column(String(1000), nullable=True)
    datatype = Column(String(100), nullable=True)
    sha256 = Column(String(64), nullable=False, index=True)
    blob_name = Column(String(80), nullable=False)
    byte_size = Column(Integer, nullable=False)
    unit_count = Column(Integer, nullable=False, default=0)
    locked_unit_count = Column(Integer, nullable=False, default=0)
    segment_count = Column(Integer, nullable=False, default=0)
    editable_segment_count = Column(Integer, nullable=False, default=0)
    imported_at = Column(DateTime, nullable=False, default=utcnow)
    imported_by = Column(String(80), nullable=False, default="local-user")

    project = relationship("Project", back_populates="documents")
    segments = relationship(
        "Segment", back_populates="document", cascade="all, delete-orphan", order_by="Segment.ordinal"
    )


class Segment(Base):
    __tablename__ = "segments"
    __table_args__ = (
        UniqueConstraint("document_id", "ordinal", name="uq_segment_document_ordinal"),
        UniqueConstraint("document_id", "segment_key", name="uq_segment_key"),
    )

    id = Column(Integer, primary_key=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    ordinal = Column(Integer, nullable=False)
    unit_ordinal = Column(Integer, nullable=False)
    unit_id = Column(String(300), nullable=False)
    segment_id = Column(String(300), nullable=False)
    segment_key = Column(String(650), nullable=False)
    editable = Column(Boolean, nullable=False, default=True)
    locked = Column(Boolean, nullable=False, default=False)
    vendor_status = Column(String(200), nullable=True)
    source_locale = Column(String(35), nullable=True)
    target_locale = Column(String(35), nullable=True)
    source_tokens_json = Column(Text, nullable=False)
    target_tokens_json = Column(Text, nullable=False)
    imported_target_tokens_json = Column(Text, nullable=False)
    source_text = Column(Text, nullable=False, default="")
    target_text = Column(Text, nullable=False, default="")
    imported_target_text = Column(Text, nullable=False, default="")
    status = Column(String(20), nullable=False, default="untranslated", index=True)
    current_version_no = Column(Integer, nullable=False, default=1)
    approved_version_no = Column(Integer, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    approved_by = Column(String(80), nullable=True)
    target_container_path_json = Column(Text, nullable=True)
    target_self_closing = Column(Boolean, nullable=False, default=False)
    create_target_after_path_json = Column(Text, nullable=True)
    create_target_qualname = Column(String(100), nullable=False, default="target")
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    document = relationship("Document", back_populates="segments")
    versions = relationship(
        "SegmentVersion", back_populates="segment", cascade="all, delete-orphan",
        order_by="SegmentVersion.version_no",
    )


class SegmentVersion(Base):
    __tablename__ = "segment_versions"
    __table_args__ = (
        UniqueConstraint("segment_id", "version_no", name="uq_version_segment_no"),
    )

    id = Column(Integer, primary_key=True)
    segment_id = Column(Integer, ForeignKey("segments.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no = Column(Integer, nullable=False)
    target_tokens_json = Column(Text, nullable=False)
    target_text = Column(Text, nullable=False, default="")
    author = Column(String(80), nullable=False)
    action = Column(String(20), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    segment = relationship("Segment", back_populates="versions")


class QaDismissal(Base):
    __tablename__ = "qa_dismissals"
    __table_args__ = (
        UniqueConstraint("segment_id", "rule_id", "fingerprint", name="uq_dismissal_issue"),
    )

    id = Column(Integer, primary_key=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    segment_id = Column(Integer, ForeignKey("segments.id", ondelete="CASCADE"), nullable=False, index=True)
    rule_id = Column(String(80), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    reason = Column(Text, nullable=False)
    dismissed_by = Column(String(80), nullable=False, default="local-user")
    created_at = Column(DateTime, nullable=False, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    document_id = Column(Integer, nullable=True, index=True)
    segment_id = Column(Integer, nullable=True, index=True)
    action = Column(String(80), nullable=False, index=True)
    details_json = Column(Text, nullable=False, default="{}")
    actor = Column(String(80), nullable=False, default="local-user")
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)


class ExportRecord(Base):
    __tablename__ = "exports"

    id = Column(Integer, primary_key=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    filename = Column(String(500), nullable=False)
    relpath = Column(String(1000), nullable=False)
    sha256 = Column(String(64), nullable=False)
    byte_size = Column(Integer, nullable=False)
    edited_segment_count = Column(Integer, nullable=False, default=0)
    validation_json = Column(Text, nullable=False, default="{}")
    created_by = Column(String(80), nullable=False, default="local-user")
    created_at = Column(DateTime, nullable=False, default=utcnow)


class ReportRecord(Base):
    __tablename__ = "reports"

    id = Column(Integer, primary_key=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(20), nullable=False)
    filename = Column(String(500), nullable=False)
    relpath = Column(String(1000), nullable=False)
    issue_count = Column(Integer, nullable=False, default=0)
    created_by = Column(String(80), nullable=False, default="local-user")
    created_at = Column(DateTime, nullable=False, default=utcnow)


class TmUnit(Base):
    """One translation-memory unit (source/target pair) with scope metadata.

    ``project_id`` NULL means the unit is shared across projects; ``client``
    and ``domain`` empty strings act as wildcards.  A unit is never split.
    """

    __tablename__ = "tm_units"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    client = Column(String(120), nullable=False, default="", server_default="", index=True)
    domain = Column(String(120), nullable=False, default="", server_default="", index=True)
    source_locale = Column(String(35), nullable=False, default="en")
    target_locale = Column(String(35), nullable=False, default="ar")
    source_text = Column(Text, nullable=False)
    target_text = Column(Text, nullable=False)
    source_norm = Column(Text, nullable=False, default="")
    approved = Column(Boolean, nullable=False, default=False, index=True)
    origin = Column(String(40), nullable=False, default="manual")
    note = Column(Text, nullable=False, default="")
    created_by = Column(String(80), nullable=False, default="local-user")
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class TermEntry(Base):
    """A term-base entry (approved term, draft suggestion or forbidden term)."""

    __tablename__ = "term_entries"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    client = Column(String(120), nullable=False, default="", server_default="", index=True)
    domain = Column(String(120), nullable=False, default="", server_default="", index=True)
    source_locale = Column(String(35), nullable=False, default="en")
    target_locale = Column(String(35), nullable=False, default="ar")
    source_term = Column(Text, nullable=False)
    target_term = Column(Text, nullable=False, default="")
    forbidden = Column(Boolean, nullable=False, default=False)
    approved = Column(Boolean, nullable=False, default=True)
    case_sensitive = Column(Boolean, nullable=False, default=False)
    note = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class StyleDocument(Base):
    """Uploaded style guide or reference document split into sections."""

    __tablename__ = "style_documents"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    client = Column(String(120), nullable=False, default="", server_default="")
    domain = Column(String(120), nullable=False, default="", server_default="")
    kind = Column(String(20), nullable=False, default="style")
    title = Column(String(300), nullable=False)
    filename = Column(String(400), nullable=False, default="")
    source_locale = Column(String(35), nullable=True)
    target_locale = Column(String(35), nullable=True)
    content_text = Column(Text, nullable=False)
    char_count = Column(Integer, nullable=False, default=0)
    section_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    sections = relationship(
        "StyleSection",
        back_populates="document",
        cascade="all, delete-orphan",
        order_by="StyleSection.ordinal",
    )


class StyleSection(Base):
    __tablename__ = "style_sections"

    id = Column(Integer, primary_key=True)
    document_id = Column(
        Integer, ForeignKey("style_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ordinal = Column(Integer, nullable=False)
    heading = Column(String(400), nullable=False, default="")
    content = Column(Text, nullable=False)
    char_count = Column(Integer, nullable=False, default=0)
    content_hash = Column(String(64), nullable=False, default="")

    document = relationship("StyleDocument", back_populates="sections")


class EmbeddingVector(Base):
    """Persisted embedding for one indexable record (TM unit or style section)."""

    __tablename__ = "embedding_vectors"
    __table_args__ = (
        UniqueConstraint("item_type", "item_id", "model", name="uq_embedding_item_model"),
    )

    id = Column(Integer, primary_key=True)
    item_type = Column(String(20), nullable=False, index=True)
    item_id = Column(Integer, nullable=False, index=True)
    model = Column(String(120), nullable=False, index=True)
    dim = Column(Integer, nullable=False, default=0)
    content_hash = Column(String(64), nullable=False, default="")
    vector_json = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class IndexState(Base):
    """Singleton row tracking the retrieval index's embedding model and revisions."""

    __tablename__ = "index_state"

    id = Column(Integer, primary_key=True)
    embedding_model = Column(String(120), nullable=False, default="")
    provider = Column(String(60), nullable=False, default="")
    dim = Column(Integer, nullable=False, default=0)
    tm_revision = Column(Integer, nullable=False, default=0)
    style_revision = Column(Integer, nullable=False, default=0)
    rebuild_count = Column(Integer, nullable=False, default=0)
    last_rebuild_reason = Column(String(60), nullable=False, default="initial")
    previous_model = Column(String(120), nullable=True)
    item_counts_json = Column(Text, nullable=False, default="{}")
    built_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key = Column(String(80), primary_key=True)
    value_json = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class RetrievalRecord(Base):
    """What retrieval found for a segment at a given segment version."""

    __tablename__ = "retrieval_records"

    id = Column(Integer, primary_key=True)
    document_id = Column(
        Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    segment_id = Column(
        Integer, ForeignKey("segments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    segment_version = Column(Integer, nullable=False, default=1)
    embedding_model = Column(String(120), nullable=False, default="")
    # Knowledge revisions at the time the payload was computed.  When TM,
    # term-base or style material changes, the revisions differ and cached
    # retrieval is recomputed instead of showing stale material.
    tm_revision = Column(Integer, nullable=False, default=0)
    style_revision = Column(Integer, nullable=False, default=0)
    payload_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=utcnow)


class AiProposal(Base):
    """A stored AI suggestion.  It never edits a segment or file by itself."""

    __tablename__ = "ai_proposals"

    id = Column(Integer, primary_key=True)
    document_id = Column(
        Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    segment_id = Column(
        Integer, ForeignKey("segments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    base_version = Column(Integer, nullable=False, default=1)
    kind = Column(String(20), nullable=False, default="translate")
    provider = Column(String(80), nullable=False, default="")
    model = Column(String(120), nullable=False, default="")
    proposed_text = Column(Text, nullable=False, default="")
    target_tokens_json = Column(Text, nullable=True)
    applicable = Column(Boolean, nullable=False, default=False)
    invalid_reason = Column(String(300), nullable=True)
    status = Column(String(20), nullable=False, default="pending", index=True)
    qa_json = Column(Text, nullable=False, default="[]")
    qa_summary_json = Column(Text, nullable=False, default="{}")
    prompt_meta_json = Column(Text, nullable=False, default="{}")
    retrieval_id = Column(Integer, nullable=True)
    accepted_version_no = Column(Integer, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------------------
# Engine / session helpers


def make_engine(home: Optional[Path] = None) -> Engine:
    paths = AppPaths(resolve_home(home)).ensure()
    url = "sqlite:///" + str(paths.db_file).replace("\\", "/")
    engine = create_engine(
        url,
        future=True,
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()

    return engine


def make_session_factory(engine: Engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def create_all(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    ensure_schema(engine)


def ensure_schema(engine: Engine) -> None:
    """Add columns introduced after a database file was first created.

    ``create_all`` creates missing tables but never alters existing ones.  A
    pre-Phase-2 database has no ``client``/``domain`` columns on ``projects``;
    adding them here keeps older local data usable without a migration tool.
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    planned = {
        "projects": {
            "client": "ALTER TABLE projects ADD COLUMN client VARCHAR(120) NOT NULL DEFAULT ''",
            "domain": "ALTER TABLE projects ADD COLUMN domain VARCHAR(120) NOT NULL DEFAULT ''",
        },
        "retrieval_records": {
            "tm_revision": "ALTER TABLE retrieval_records ADD COLUMN tm_revision INTEGER NOT NULL DEFAULT 0",
            "style_revision": "ALTER TABLE retrieval_records ADD COLUMN style_revision INTEGER NOT NULL DEFAULT 0",
        },
    }
    statements = []
    for table, wanted in planned.items():
        if table not in tables:
            continue
        columns = {col["name"] for col in inspector.get_columns(table)}
        for name, ddl in wanted.items():
            if name not in columns:
                statements.append(ddl)
    if statements:
        with engine.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))


def default_project(session: Session) -> Project:
    project = session.query(Project).order_by(Project.id.asc()).first()
    if project is not None:
        return project
    from .config import DEFAULT_ARABIC_PROFILE, DEFAULT_QA_THRESHOLDS

    project = Project(
        name="Default Project",
        source_locale="en",
        target_locale="ar",
        arabic_profile_json=dumps_json(DEFAULT_ARABIC_PROFILE),
        qa_thresholds_json=dumps_json(DEFAULT_QA_THRESHOLDS),
        offline_locked=True,
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    return project
