"""Redaction is invariant 3 — the model must never receive a real name or a raw
identifier. The redaction logic itself is standard-library only; importing it
through the `gateway` package pulls in pydantic, so these are gated on it.
"""
from __future__ import annotations

import pytest

from gateway.redaction import assert_clean, redact, rehydrate

SAMPLE = (
    "Thandeka Mokoena is a service-desk analyst. Contact: thandeka.m@example.co.za, "
    "071 234 5678. ID 9002204800083. Portfolio at https://thandeka.dev/cv. "
    "Ms Mokoena led the POS rollout."
)


def test_known_name_is_replaced_everywhere():
    r = redact(SAMPLE, known_identifiers={"Thandeka Mokoena": "Candidate A", "Ms Mokoena": "Candidate A"})
    assert "Thandeka Mokoena" not in r.text
    assert "Ms Mokoena" not in r.text
    assert r.text.count("Candidate A") == 2


def test_structured_identifiers_are_tokenised():
    r = redact(SAMPLE, known_identifiers={"Thandeka Mokoena": "Candidate A"})
    assert "thandeka.m@example.co.za" not in r.text
    assert "9002204800083" not in r.text
    assert "071 234 5678" not in r.text
    assert "https://thandeka.dev/cv" not in r.text
    assert "<EMAIL_1>" in r.text
    assert "<ID_1>" in r.text


def test_assert_clean_passes_on_redacted_text_and_raises_on_raw():
    r = redact(SAMPLE, known_identifiers={"Thandeka Mokoena": "Candidate A", "Ms Mokoena": "Candidate A"})
    assert_clean(r.text)  # must not raise
    with pytest.raises(ValueError):
        assert_clean(SAMPLE)


def test_repeated_identifier_gets_one_stable_token():
    text = "Mail a@b.co then a@b.co again"
    r = redact(text)
    assert r.text == "Mail <EMAIL_1> then <EMAIL_1> again"


def test_rehydrate_is_the_inverse_for_the_token_map():
    r = redact(SAMPLE, known_identifiers={"Thandeka Mokoena": "Candidate A"})
    back = rehydrate(r.text, r.token_map)
    assert "thandeka.m@example.co.za" in back
    assert "9002204800083" in back


def test_redaction_does_not_mutate_input():
    original = SAMPLE
    redact(SAMPLE, known_identifiers={"Thandeka Mokoena": "Candidate A"})
    assert SAMPLE == original
