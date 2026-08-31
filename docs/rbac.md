# RBAC — roles, permissions, and the auth interface

Custom for now. The whole check sits behind one interface so an OIDC / SAML
provider replaces the *authentication* half later without touching the
*authorisation* half or any caller.

---

## The interface to code against

```python
# api/app/auth/base.py

@dataclass(frozen=True)
class Principal:
    user_id: str
    roles: frozenset[str]
    permissions: frozenset[str]          # flattened from roles at session load

class Authenticator(Protocol):
    """Swap this implementation for OIDC later. Nothing else changes."""
    async def authenticate(self, request) -> Principal | None: ...

# FastAPI dependency used on every route:
def require(permission: str) -> Callable: ...
#   raises 403 unless permission in principal.permissions
#   raises 401 if no principal
```

Phase 0 implementation: `PasswordAuthenticator` — argon2id hashes in the
`users` table, session id in a signed http-only cookie, session record in Redis
(so revocation is instant). No password reset flow in Phase 0; HR Admin sets
passwords.

---

## Data model

```
users              id, email, display_name, password_hash, status, created_at
roles              key, name, description
user_roles         user_id, role_key
role_permissions   role_key, permission            # seeded, not user-editable in P0
sessions           (Redis) session_id -> {user_id, created_at, expires_at}
```

Permissions are flat strings (`requisition.create`, `rubric.approve`, …).
Roles are bundles of them. A user has one or more roles. The session load
flattens roles → permission set once.

---

## Roles at launch

| Role key | Name | Purpose |
|---|---|---|
| `hiring_manager` | Hiring Manager | Owns a requisition end to end; approves its rubric; decides who advances |
| `recruiter` | Recruiter / HR | Everything a hiring manager can, across all requisitions; runs the manual-review queue; uploads transcripts and OAD PDFs |
| `hr_admin` | HR Admin | Users & roles, retention config, adverse-impact report, audit export |
| `ee_reporting` | EE Reporting | The only role that can read the EE store. Cannot see candidate scores. |
| `auditor` | Auditor | Read-only across assessments, decisions, audit log. No data entry. |

---

## Permission matrix

| Permission | hiring_manager | recruiter | hr_admin | ee_reporting | auditor |
|---|:--:|:--:|:--:|:--:|:--:|
| `requisition.create` | own | ● | ● | | |
| `requisition.read` | own | ● | ● | | ● |
| `document.upload` | own | ● | ● | | |
| `rubric.edit` | own | ● | ● | | |
| `rubric.approve` | **own** | | | | |
| `pipeline.run` | own | ● | ● | | |
| `assessment.read` | own | ● | ● | | ● |
| `review.override` | own | ● | ● | | |
| `manual_queue.resolve` | | ● | ● | | |
| `decision.record` | own | ● | ● | | |
| `report.export` | own | ● | ● | | ● |
| `user.manage` | | | ● | | |
| `retention.configure` | | | ● | | |
| `audit.read` | | | ● | | ● |
| `adverse_impact.run` | | | ● | | |
| `ee.read` | | | | ● | |

"own" = scoped to requisitions where `hiring_manager_id == principal.user_id`,
enforced in the query layer, not just the route guard.

`rubric.approve` is deliberately **only** `hiring_manager` and **only** on their
own requisition — this is the human checkpoint that gates all scoring. A
recruiter acting for a manager is given the `hiring_manager` role on that
requisition, so the approval is always attributable to a named manager.

---

## Import boundary

`ee.*` must never be imported by anything under `assessments/`, `rubrics/`,
`candidates/`, `workers/evaluate.py`, or `gateway/`. Add a CI check
(`import-linter` contract or a grep in the pipeline) that fails the build if it is.
