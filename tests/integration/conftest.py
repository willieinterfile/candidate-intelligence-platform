"""Integration tests — real Postgres, real SQLAlchemy, real FastAPI routing.

Skipped unless CIP_TEST_DATABASE_URL is set. Run them with:

    docker run -d --name cip-pg -e POSTGRES_DB=cip -e POSTGRES_USER=cip \
        -e POSTGRES_PASSWORD=cip -p 5433:5432 postgres:16

    DATABASE_URL=postgresql+psycopg://cip:cip@localhost:5433/cip \
    CIP_TEST_DATABASE_URL=1 GATEWAY_DRY_RUN=true pytest tests/integration

`DATABASE_URL` must be exported *before* pytest starts (app.config reads the
environment once, at import). The schema is created from the ORM metadata — the
Alembic migration is checked separately (`alembic check`).
"""
from __future__ import annotations

import os
import uuid

import pytest

_ENABLED = bool(os.environ.get("CIP_TEST_DATABASE_URL"))
pytestmark = pytest.mark.skipif(not _ENABLED, reason="set CIP_TEST_DATABASE_URL to run")

if _ENABLED:
    from sqlalchemy import text

    # every module that defines a model, so Base.metadata is complete
    from app import (  # noqa: F401
        audit, auth, requisitions as _req, rubrics, candidates as _cand,
        documents, extractions, assessments, decisions, ee, pipeline,
    )
    from app.auth import Role, User, hash_password
    from app.candidates import Candidate
    from app.db import Base, SessionLocal, engine
    from app.deps import get_db, get_principal
    from app.ee import EERecord
    from app.rbac import ROLE_PERMISSIONS
    from app.requisitions import Requisition
    from app.rubrics import Rubric


@pytest.fixture(scope="session", autouse=True)
def _schema():
    # Full reset — also clears any alembic_version left by a prior `alembic` run
    # on this database. Integration tests own the schema for the session.
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS ee CASCADE"))
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        conn.execute(text("CREATE SCHEMA ee"))
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def db(_schema):
    _tables = ", ".join(
        f'"{t.schema}"."{t.name}"' if t.schema else f'"{t.name}"'
        for t in Base.metadata.sorted_tables
    )
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {_tables} RESTART IDENTITY CASCADE"))
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def client(db):
    from fastapi.testclient import TestClient
    from app.main import app

    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def as_user(client):
    """Call ``as_user("permission", ...)`` to authenticate the TestClient as a
    principal holding exactly those permissions."""
    from app.auth import Principal
    from app.main import app

    def _set(*permissions: str, user_id: uuid.UUID | None = None) -> Principal:
        p = Principal(user_id=user_id or uuid.uuid4(), email="tester@interfile.co.za",
                      display_name="Tester", roles=frozenset(),
                      permissions=frozenset(permissions))
        app.dependency_overrides[get_principal] = lambda: p
        return p

    return _set


# --- seed helpers ---------------------------------------------------------

@pytest.fixture
def seed_roles(db):
    for key in ROLE_PERMISSIONS:
        db.add(Role(key=key, name=key, description=""))
    db.commit()


@pytest.fixture
def make_user(db, seed_roles):
    def _make(email: str, *role_keys: str) -> User:
        u = User(email=email, display_name=email.split("@")[0],
                 password_hash=hash_password("x"),
                 roles=[db.get(Role, k) for k in role_keys])
        db.add(u)
        db.commit()
        return u
    return _make


@pytest.fixture
def make_requisition(db):
    def _make(hiring_manager_id: uuid.UUID, *, status: str = "scoring",
              reference: str = "R0001") -> Requisition:
        r = Requisition(reference=reference, title="Test role",
                        hiring_manager_id=hiring_manager_id, status=status)
        db.add(r)
        db.commit()
        return r
    return _make


@pytest.fixture
def make_rubric(db):
    def _make(requisition_id: uuid.UUID, *, status: str = "approved") -> Rubric:
        content = {
            "mandatory": [{"key": "matric", "text": "Grade 12", "fail_if": "no matric"}],
            "criteria": [
                {"key": "depth", "weight": 20, "text": "support depth"},
                {"key": "comms", "weight": 5, "text": "communication"},
            ],
            "bands": {"advance": ">= 3.5"},
        }
        rb = Rubric(requisition_id=requisition_id, version=1, status=status, content=content)
        db.add(rb)
        db.commit()
        return rb
    return _make


@pytest.fixture
def make_candidate(db):
    def _make(requisition_id: uuid.UUID, name: str, *, identity_status: str = "resolved",
              outcome: str = "in_pipeline", ee_record_id: uuid.UUID | None = None) -> Candidate:
        c = Candidate(requisition_id=requisition_id, display_name=name,
                      identity_status=identity_status, outcome=outcome,
                      ee_record_id=ee_record_id)
        db.add(c)
        db.commit()
        return c
    return _make


@pytest.fixture
def make_document(db):
    from app.documents import Document

    def _make(requisition_id: uuid.UUID, candidate_id: uuid.UUID | None = None, *,
              doc_type: str = "cv", storage_key: str | None = None, **kw) -> "Document":
        d = Document(requisition_id=requisition_id, candidate_id=candidate_id,
                     doc_type=doc_type, filename="f.pdf",
                     storage_key=storage_key or f"k/{uuid.uuid4()}.pdf", **kw)
        db.add(d)
        db.commit()
        return d
    return _make


@pytest.fixture
def make_ee_record(db):
    def _make(requisition_ref: str, group: str, **kw) -> EERecord:
        r = EERecord(requisition_ref=requisition_ref, designated_group=group, **kw)
        db.add(r)
        db.commit()
        return r
    return _make
