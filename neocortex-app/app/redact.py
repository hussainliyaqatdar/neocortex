"""PII redaction. Runs before any text reaches the model or a trace.

Phase 0 scope: deterministic regex rules plus a known-names list. This is deliberately simple.
Phase 1 replaces it with Microsoft Presidio (NER-based). Free-text names that are not in the
known-names list can slip through here, and the spike report says so.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
PHONE = re.compile(r"(?<![\w.])(?:\+?\d{1,3}[\s.\-]?)?(?:\(\d{3}\)|\d{3})[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\w)")
CARD_CANDIDATE = re.compile(r"\b(?:\d[ \-]?){13,19}\b")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


class Redactor:
    def __init__(self, known_names: Iterable[str] = ()):
        self._names: re.Pattern[str] | None = None
        self.set_known_names(known_names)

    def set_known_names(self, names: Iterable[str]) -> None:
        cleaned = sorted({n.strip() for n in names if n and len(n.strip()) >= 3}, key=len, reverse=True)
        if not cleaned:
            self._names = None
            return
        # One combined pattern keeps this fast even with thousands of names.
        self._names = re.compile(r"\b(?:" + "|".join(re.escape(n) for n in cleaned) + r")\b", re.IGNORECASE)

    def text(self, s: str) -> str:
        if not s:
            return s
        out = EMAIL.sub("[EMAIL]", s)
        out = SSN.sub("[SSN]", out)

        def card(m: re.Match[str]) -> str:
            digits = re.sub(r"\D", "", m.group(0))
            return "[CARD]" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else m.group(0)

        out = CARD_CANDIDATE.sub(card, out)
        out = PHONE.sub("[PHONE]", out)
        out = IPV4.sub("[IP]", out)
        if self._names is not None:
            out = self._names.sub("[NAME]", out)
        return out

    def obj(self, x: Any) -> Any:
        """Redact every string inside a JSON-like structure."""
        if isinstance(x, str):
            return self.text(x)
        if isinstance(x, dict):
            return {k: self.obj(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [self.obj(v) for v in x]
        return x


# One shared instance. The app fills in known names (customers, call attendees) at startup.
redactor = Redactor()


def contains_pii(s: str) -> list[str]:
    """Used by tests and the spike checks to prove nothing leaked."""
    found = []
    if EMAIL.search(s):
        found.append("email")
    if SSN.search(s):
        found.append("ssn")
    if PHONE.search(s):
        found.append("phone")
    for m in CARD_CANDIDATE.finditer(s):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            found.append("card")
            break
    return found
