"""PII and secret detection/redaction.

Applied in three places:
1. user input before it is sent to a hosted LLM (and before logging),
2. document text at ingestion (optional, per policy),
3. model output before it is returned (output filtering).

Detectors are regex-based with validation (Luhn for cards) to keep false
positives low. For higher recall in production, layer a NER model (e.g.
Microsoft Presidio) behind the same ``PIIFilter`` interface.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field


def _luhn_ok(number: str) -> bool:
    digits = [int(d) for d in re.sub(r"\D", "", number)]
    if not 13 <= len(digits) <= 19:
        return False
    checksum = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        checksum += d
    return checksum % 10 == 0


@dataclass(frozen=True)
class _Detector:
    kind: str
    pattern: re.Pattern[str]
    validate: Callable[[str], bool] | None = None


_DETECTORS: tuple[_Detector, ...] = (
    _Detector("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    _Detector("SSN", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    _Detector("CREDIT_CARD", re.compile(r"\b(?:\d[ -]?){13,19}\b"), _luhn_ok),
    _Detector(
        "PHONE",
        re.compile(r"(?<!\w)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\w)"),
    ),
    _Detector("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    _Detector(
        "API_KEY",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{36}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
        ),
    ),
    _Detector(
        "IP_ADDRESS",
        re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"),
    ),
)


@dataclass
class RedactionResult:
    text: str
    findings: dict[str, int] = field(default_factory=dict)

    @property
    def found(self) -> bool:
        return bool(self.findings)


class PIIFilter:
    def __init__(self, *, enabled: bool = True, kinds: set[str] | None = None) -> None:
        self._enabled = enabled
        self._detectors = [d for d in _DETECTORS if kinds is None or d.kind in kinds]

    def redact(self, text: str) -> RedactionResult:
        if not self._enabled or not text:
            return RedactionResult(text=text)
        findings: dict[str, int] = {}
        for det in self._detectors:

            def _sub(m: re.Match[str], det: _Detector = det) -> str:
                if det.validate and not det.validate(m.group(0)):
                    return m.group(0)
                findings[det.kind] = findings.get(det.kind, 0) + 1
                return f"[REDACTED_{det.kind}]"

            text = det.pattern.sub(_sub, text)
        return RedactionResult(text=text, findings=findings)

    def contains_pii(self, text: str) -> bool:
        return self.redact(text).found
