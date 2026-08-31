"""PII redaction and re-hydration.

Called BEFORE the request payload is built (invariant 3). The model only ever
sees "Candidate A", "<PHONE_1>", etc. `rehydrate` puts the real values back into
the model's response locally.

Phase 0 covers the structured identifiers with high precision. Names are handled
by passing them in explicitly (`known_identifiers`) from the Candidate / Document
record — do NOT rely on the regexes for names. A spaCy NER pass is a worthwhile
later addition as a backstop, flagged below.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# South African ID number: 13 digits. (YYMMDD SSSS C A Z)
_SA_ID = re.compile(r"\b\d{13}\b")
# SA phone numbers: +27 / 0 followed by 9 digits, tolerating spaces / dashes / parens.
_PHONE = re.compile(r"(?:\+?27|\b0)(?:[\s\-().]*\d){9}\b")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_URL = re.compile(r"https?://\S+")


@dataclass
class RedactionResult:
    text: str
    token_map: dict[str, str] = field(default_factory=dict)  # token -> original


def _tokenise(text: str, pattern: re.Pattern, prefix: str, token_map: dict[str, str]) -> str:
    seen: dict[str, str] = {v: k for k, v in token_map.items()}
    counter = len([k for k in token_map if k.startswith(f"<{prefix}_")]) + 1

    def repl(m: re.Match) -> str:
        nonlocal counter
        original = m.group(0)
        if original in seen:
            return seen[original]
        token = f"<{prefix}_{counter}>"
        counter += 1
        token_map[token] = original
        seen[original] = token
        return token

    return pattern.sub(repl, text)


def redact(text: str, *, known_identifiers: dict[str, str] | None = None) -> RedactionResult:
    """known_identifiers: {literal string in the text -> stable token}, e.g.
       {"Thandeka Mokoena": "Candidate A", "Ms Mokoena": "Candidate A"}.
    """
    token_map: dict[str, str] = {}
    out = text

    for literal, token in sorted((known_identifiers or {}).items(), key=lambda kv: -len(kv[0])):
        if literal and literal in out:
            out = out.replace(literal, token)
            token_map[token] = literal

    out = _tokenise(out, _EMAIL, "EMAIL", token_map)
    out = _tokenise(out, _SA_ID, "ID", token_map)
    out = _tokenise(out, _PHONE, "PHONE", token_map)
    out = _tokenise(out, _URL, "URL", token_map)

    # TODO (Phase 1+): spaCy NER pass for PERSON / GPE as a backstop for names
    # and addresses the caller didn't supply. Flag low-confidence residue for a
    # human rather than sending it.
    return RedactionResult(text=out, token_map=token_map)


def rehydrate(text: str, token_map: dict[str, str]) -> str:
    out = text
    for token, original in token_map.items():
        out = out.replace(token, original)
    return out


def assert_clean(text: str) -> None:
    """Belt-and-braces: raise if an obvious identifier survived redaction."""
    for pat, name in ((_EMAIL, "email"), (_SA_ID, "SA ID"), (_PHONE, "phone")):
        if pat.search(text):
            raise ValueError(f"redaction left a {name} in the payload")
