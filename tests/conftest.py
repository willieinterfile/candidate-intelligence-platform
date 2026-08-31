"""Shared test setup.

`pytest.ini` already puts `platform/` and `platform/api/` on the path; this file
adds a couple of convenience fixtures and keeps the tests that only need
standard-library modules (redaction, import boundaries) runnable before the app
dependencies are installed.
"""
from __future__ import annotations

import importlib.util

import pytest

_HAVE_PYDANTIC = importlib.util.find_spec("pydantic") is not None
_HAVE_SQLALCHEMY = importlib.util.find_spec("sqlalchemy") is not None

requires_pydantic = pytest.mark.skipif(not _HAVE_PYDANTIC, reason="pydantic not installed")
requires_app_deps = pytest.mark.skipif(
    not (_HAVE_PYDANTIC and _HAVE_SQLALCHEMY), reason="app dependencies not installed"
)
