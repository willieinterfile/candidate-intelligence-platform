"""Route-level authorisation matrix.

Every protected route must:
  - 401 with no principal,
  - 403 with a principal that lacks the route's permission,
  - get *past* the guard (not 401/403) with a principal that holds it.

The guard (`deps.require`) runs before the route body, so a fake DB session is
enough — routes that hold the permission fall through to a 404 / 422, which is
all we assert.
"""
from __future__ import annotations

import uuid

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import Principal  # noqa: E402
from app.deps import get_db, get_principal  # noqa: E402
from app.main import app  # noqa: E402

_RID = "11111111-1111-1111-1111-111111111111"
_CID = "22222222-2222-2222-2222-222222222222"

# (method, path, required_permission)
PROTECTED = [
    ("post", "/requisitions", "requisition.create"),
    ("get", "/requisitions", "requisition.read"),
    ("post", f"/requisitions/{_RID}/rubric/parse", "rubric.edit"),
    ("post", f"/requisitions/{_RID}/rubric/approve", "rubric.approve"),
    ("post", f"/requisitions/{_RID}/pipeline/sift", "pipeline.run"),
    ("get", f"/requisitions/{_RID}/assessments", "assessment.read"),
    ("get", f"/requisitions/{_RID}/shortlist", "assessment.read"),
    ("get", f"/requisitions/{_RID}/summary", "assessment.read"),
    ("post", f"/requisitions/{_RID}/decisions", "decision.record"),
    ("get", f"/requisitions/{_RID}/candidates/queue", "requisition.read"),
    ("post", f"/requisitions/{_RID}/candidates/{_CID}/resolve", "manual_queue.resolve"),
    ("get", f"/requisitions/{_RID}/documents", "requisition.read"),
    ("get", f"/requisitions/{_RID}/documents/job-spec/content", "requisition.read"),
    ("get", "/ee/records", "ee.read"),
    ("get", f"/requisitions/{_RID}/adverse-impact", "adverse_impact.run"),
    ("get", "/users", "user.manage"),
    ("post", "/users", "user.manage"),
]

ALL_PERMS = {perm for _, _, perm in PROTECTED}


class _FakeDB:
    def __getattr__(self, _):
        return self._noop

    def _noop(self, *a, **k):
        return self

    # terminal accessors used by the routers
    def get(self, *a, **k):
        return None

    def scalar(self, *a, **k):
        return None

    def scalars(self, *a, **k):
        return _FakeResult()

    def query(self, *a, **k):
        return _FakeResult()


class _FakeResult:
    def __iter__(self):
        return iter([])

    def __getattr__(self, _):
        return self._chain

    def _chain(self, *a, **k):
        return self

    def all(self):
        return []

    def first(self):
        return None


def _principal(perms: set[str]) -> Principal:
    return Principal(user_id=uuid.UUID(_CID), email="t@interfile.co.za",
                     display_name="Tester", roles=frozenset(),
                     permissions=frozenset(perms))


@pytest.fixture(autouse=True)
def _fake_db():
    app.dependency_overrides[get_db] = lambda: _FakeDB()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


def _call(client, method, path):
    if method == "post":
        return client.post(path, json={})
    return client.get(path)


@pytest.mark.parametrize("method, path, perm", PROTECTED)
def test_no_principal_is_401(client, method, path, perm):
    assert _call(client, method, path).status_code == 401


@pytest.mark.parametrize("method, path, perm", PROTECTED)
def test_principal_without_the_permission_is_403(client, method, path, perm):
    app.dependency_overrides[get_principal] = lambda: _principal(ALL_PERMS - {perm})
    try:
        assert _call(client, method, path).status_code == 403
    finally:
        app.dependency_overrides.pop(get_principal, None)


@pytest.mark.parametrize("method, path, perm", PROTECTED)
def test_principal_with_the_permission_gets_past_the_guard(client, method, path, perm):
    app.dependency_overrides[get_principal] = lambda: _principal({perm})
    try:
        assert _call(client, method, path).status_code not in (401, 403)
    finally:
        app.dependency_overrides.pop(get_principal, None)
