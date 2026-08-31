"""The arq worker entry point must register every model, so SQLAlchemy can
resolve cross-schema foreign keys (candidates.ee_record_id -> ee.ee_records)
the first time a worker touches the DB. Regression guard: importing
workers.ingest alone does NOT pull app.ee (invariant 7), so workers.settings
must.
"""
from __future__ import annotations

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("arq")


def test_worker_settings_resolves_all_mappers():
    import workers.settings  # noqa: F401
    from sqlalchemy.orm import configure_mappers

    configure_mappers()  # raises NoReferencedTableError if a FK target is unregistered
