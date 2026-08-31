"""workers.retention — the pure bits: period parsing and rule classification.

The delete routines run SQL against a live schema (not covered here — see
tests/README.md); this pins the parts that decide *what* the cron acts on.
"""
from __future__ import annotations

import datetime as dt
import pathlib

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("yaml")
import yaml  # noqa: E402

from workers.retention import _handler_for, _period_to_timedelta  # noqa: E402

CONFIG = pathlib.Path(__file__).resolve().parents[1] / "config" / "retention.yml"


@pytest.mark.parametrize("text_value, expected", [
    ("12 months", dt.timedelta(days=360)),
    ("3 years", dt.timedelta(days=365 * 3)),
    ("7 years", dt.timedelta(days=365 * 7)),
    ("14 days", dt.timedelta(days=14)),
    ("until_transcript_verified", None),
    ("as_long_as_any_related_record_exists", None),
    ("", None),
])
def test_period_to_timedelta(text_value, expected):
    assert _period_to_timedelta(text_value) == expected


def test_handler_classification_over_the_shipped_config():
    rules = {r["name"]: r for r in yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["rules"]}
    assert _handler_for(rules["unsuccessful_candidate_documents"]) == "documents"
    assert _handler_for(rules["unsuccessful_candidate_decision_record"]) == "decision_records"
    assert _handler_for(rules["audit_log"]) == "audit_events"
    assert _handler_for(rules["ee_data"]) == "ee_records"
    # event-driven / non-delete actions: the cron leaves them alone
    assert _handler_for(rules["successful_candidate"]) is None       # then: transfer_to_employee_file
    assert _handler_for(rules["interview_audio"]) is None            # then: delete, but artifact-scoped
    assert _handler_for(rules["consent_records"]) is None            # then: delete_with_last_related_record


def test_every_time_bounded_delete_rule_has_a_handler():
    """A numeric keep_for + `then: delete` with no handler would silently retain
    data forever — guard against adding one."""
    rules = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["rules"]
    for r in rules:
        if _period_to_timedelta(r.get("keep_for", "")) is not None and r.get("then") == "delete":
            assert _handler_for(r) is not None, f"{r['name']} expires but has no delete routine"
