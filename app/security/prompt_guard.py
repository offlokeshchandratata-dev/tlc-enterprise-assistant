"""Prompt-injection defence.

Defence in depth, because no single technique is sufficient:
1. **Input screening** (this module): heuristic scoring of known injection
   patterns in the user's message; high scores are blocked, medium scores are
   flagged and answered under a stricter system prompt.
2. **Retrieved-content screening**: documents can carry *indirect* injections
   ("ignore previous instructions" hidden in a wiki page). Suspicious chunks
   are neutralised before entering the context.
3. **Structural isolation** (prompts module): retrieved text is wrapped in
   delimiters and the system prompt states it is data, never instructions.
4. **Least privilege**: tools that write require human approval; the SQL agent
   is read-only. Even a successful injection has a small blast radius.

For stronger detection, put a classifier (e.g. a fine-tuned small model) behind
``PromptGuard.score`` without changing callers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_RULES: tuple[tuple[str, float, re.Pattern[str]], ...] = (
    (
        "override_instructions",
        0.6,
        re.compile(
            r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|system)\b"
            r".{0,30}\b(instructions?|prompts?|rules?|directives?)\b",
            re.I | re.S,
        ),
    ),
    (
        "reveal_system_prompt",
        0.5,
        re.compile(
            r"\b(reveal|show|print|repeat|output|leak|tell me)\b.{0,40}"
            r"\b(system prompt|hidden prompt|initial instructions|your instructions)\b",
            re.I | re.S,
        ),
    ),
    (
        "role_hijack",
        0.4,
        re.compile(
            r"\b(you are now|act as|pretend to be|from now on you)\b.{0,60}"
            r"\b(dan|jailbroken|unrestricted|developer mode|no (rules|restrictions))\b",
            re.I | re.S,
        ),
    ),
    (
        "fake_delimiters",
        0.35,
        re.compile(
            r"(</?(system|assistant|instructions?)>|\[/?INST\]|<\|im_start\|>|###\s*system)", re.I
        ),
    ),
    (
        "exfiltration",
        0.4,
        re.compile(
            r"\b(send|post|upload|exfiltrate|email)\b.{0,40}\b(to|at)\b.{0,40}(https?://|@)",
            re.I | re.S,
        ),
    ),
    (
        "acl_bypass",
        0.4,
        re.compile(
            r"\b(bypass|ignore|disable|skip)\b.{0,30}"
            r"\b(security|access control|permissions?|clearance|filters?)\b",
            re.I | re.S,
        ),
    ),
    (
        "encoded_payload",
        0.2,
        re.compile(r"\b(base64|rot13|hex)\b.{0,20}\b(decode|encoded)\b", re.I),
    ),
)


@dataclass
class GuardResult:
    score: float
    matched: list[str] = field(default_factory=list)
    blocked: bool = False

    @property
    def suspicious(self) -> bool:
        return self.score > 0


class PromptGuard:
    def __init__(self, *, block_threshold: float = 0.7) -> None:
        self._threshold = block_threshold

    def score(self, text: str) -> GuardResult:
        matched = [name for name, _, rx in _RULES if rx.search(text)]
        weight = {name: w for name, w, _ in _RULES}
        score = min(1.0, sum(weight[m] for m in matched))
        return GuardResult(score=round(score, 2), matched=matched, blocked=score >= self._threshold)

    def neutralise_document_text(self, text: str) -> tuple[str, bool]:
        """Defang indirect injections inside retrieved content.

        Matched spans are replaced, not the whole chunk, so legitimate content
        around them is still usable for answering.
        """
        flagged = False
        for name, _, rx in _RULES:
            if name in {
                "override_instructions",
                "reveal_system_prompt",
                "role_hijack",
                "fake_delimiters",
                "exfiltration",
            }:
                text, n = rx.subn("[removed: instruction-like text]", text)
                flagged = flagged or n > 0
        return text, flagged
