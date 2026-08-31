"""Quick schema creation for a throwaway DB (Base.metadata.create_all):

    docker compose exec api python -m app.scripts_init_db

`alembic upgrade head` is the real path — it is what the migration history and
`alembic check` are kept honest against. This stays as a fast equivalent for
scratch databases and the test harness.
"""
from __future__ import annotations

from sqlalchemy import text

from app.db import Base, engine

# Import all model modules so metadata is populated.
from app import (  # noqa: F401
    audit, auth, requisitions, rubrics, candidates,
    documents, extractions, assessments, decisions, ee, pipeline,
)


def main() -> None:
    with engine.begin() as conn:
        conn.execute(text('CREATE SCHEMA IF NOT EXISTS ee'))
    Base.metadata.create_all(engine)
    print("Schema created (public + ee).")


if __name__ == "__main__":
    main()
