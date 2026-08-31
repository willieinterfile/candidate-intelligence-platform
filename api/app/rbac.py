"""Permission constants and the role -> permission seed map.

Single source of truth for authorisation. Mirrors platform/docs/rbac.md.
Roles bundle permissions; a user holds one or more roles; the session flattens
roles to a permission set once at load.
"""
from __future__ import annotations

# --- permissions -------------------------------------------------------------

REQUISITION_CREATE = "requisition.create"
REQUISITION_READ = "requisition.read"
DOCUMENT_UPLOAD = "document.upload"
RUBRIC_EDIT = "rubric.edit"
RUBRIC_APPROVE = "rubric.approve"          # hiring manager only, own requisition
PIPELINE_RUN = "pipeline.run"
ASSESSMENT_READ = "assessment.read"
REVIEW_OVERRIDE = "review.override"
MANUAL_QUEUE_RESOLVE = "manual_queue.resolve"
DECISION_RECORD = "decision.record"
REPORT_EXPORT = "report.export"
USER_MANAGE = "user.manage"
RETENTION_CONFIGURE = "retention.configure"
AUDIT_READ = "audit.read"
ADVERSE_IMPACT_RUN = "adverse_impact.run"
EE_READ = "ee.read"

ALL_PERMISSIONS = [v for k, v in list(globals().items()) if k.isupper() and isinstance(v, str)]

# --- roles -----------------------------------------------------------------

ROLE_HIRING_MANAGER = "hiring_manager"
ROLE_RECRUITER = "recruiter"
ROLE_HR_ADMIN = "hr_admin"
ROLE_EE_REPORTING = "ee_reporting"
ROLE_AUDITOR = "auditor"

# Permissions that, for hiring_manager and recruiter, are additionally scoped to
# requisitions they own / all requisitions respectively. Scoping is enforced in
# the query layer, not here — this map only says "may do it at all".
ROLE_PERMISSIONS: dict[str, list[str]] = {
    ROLE_HIRING_MANAGER: [
        REQUISITION_CREATE, REQUISITION_READ, DOCUMENT_UPLOAD,
        RUBRIC_EDIT, RUBRIC_APPROVE, PIPELINE_RUN,
        ASSESSMENT_READ, REVIEW_OVERRIDE, DECISION_RECORD, REPORT_EXPORT,
    ],
    ROLE_RECRUITER: [
        REQUISITION_CREATE, REQUISITION_READ, DOCUMENT_UPLOAD,
        RUBRIC_EDIT, PIPELINE_RUN,
        ASSESSMENT_READ, REVIEW_OVERRIDE, MANUAL_QUEUE_RESOLVE,
        DECISION_RECORD, REPORT_EXPORT,
    ],
    ROLE_HR_ADMIN: [
        REQUISITION_READ, DOCUMENT_UPLOAD, RUBRIC_EDIT, PIPELINE_RUN,
        ASSESSMENT_READ, REVIEW_OVERRIDE, MANUAL_QUEUE_RESOLVE,
        DECISION_RECORD, REPORT_EXPORT,
        USER_MANAGE, RETENTION_CONFIGURE, AUDIT_READ, ADVERSE_IMPACT_RUN,
    ],
    ROLE_EE_REPORTING: [EE_READ],
    ROLE_AUDITOR: [REQUISITION_READ, ASSESSMENT_READ, REPORT_EXPORT, AUDIT_READ],
}

ROLE_DESCRIPTIONS = {
    ROLE_HIRING_MANAGER: "Owns a requisition end to end; approves its rubric; decides who advances.",
    ROLE_RECRUITER: "Everything a hiring manager can, across all requisitions; runs the manual-review queue.",
    ROLE_HR_ADMIN: "Users & roles, retention config, adverse-impact report, audit export.",
    ROLE_EE_REPORTING: "The only role that can read the EE data store. Cannot see candidate scores.",
    ROLE_AUDITOR: "Read-only across assessments, decisions and the audit log. No data entry.",
}
