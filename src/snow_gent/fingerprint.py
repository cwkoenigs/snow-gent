"""Error fingerprinting.

Grouping errors by normalised text is what turns a firehose of individual log
lines into a handful of decisions. It also has to be *deterministic* — the same
error must fingerprint identically across runs, or suppressions and learned
lessons never match anything.

This is intentionally not done by the model: it is cheap, exact, and stable,
and every token spent asking an LLM to group strings is a token not spent on
judgement.
"""

from __future__ import annotations

import hashlib
import re

_HEX = "[0-9a-fA-F]"
_UUID = rf"\b{_HEX}{{8}}-{_HEX}{{4}}-{_HEX}{{4}}-{_HEX}{{4}}-{_HEX}{{12}}\b"
_ISO_TS = r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"

# Order matters: more specific patterns first.
_NORMALISERS: list[tuple[re.Pattern[str], str]] = [
    # UUIDs and Snowflake query IDs
    (re.compile(_UUID), "<uuid>"),
    # ISO timestamps
    (re.compile(_ISO_TS), "<ts>"),
    # Dates
    (re.compile(r"\b\d{4}-\d{2}-\d{2}\b"), "<date>"),
    # Hex blobs / long identifiers
    (re.compile(r"\b[0-9a-fA-F]{16,}\b"), "<hex>"),
    # Quoted literals: keep the quotes so structure survives
    (re.compile(r"'[^']*'"), "'<str>'"),
    (re.compile(r'"[^"]*"'), '"<str>"'),
    # File paths and stage URIs
    (re.compile(r"\b(?:s3|azure|gcs)://\S+"), "<uri>"),
    (re.compile(r"(?:/[\w.\-]+){2,}"), "<path>"),
    # Row/line/column positions
    (re.compile(r"\b(?:row|line|col|column|position|offset)\s+\d+\b", re.I), "<pos>"),
    # Bare numbers last
    (re.compile(r"\b\d+\b"), "<n>"),
]

_WHITESPACE = re.compile(r"\s+")


def normalize(message: str) -> str:
    """Strip the parts of an error message that vary between occurrences."""
    if not message:
        return ""
    text = message.strip()
    for pattern, replacement in _NORMALISERS:
        text = pattern.sub(replacement, text)
    text = _WHITESPACE.sub(" ", text).strip()
    # Long messages (stack traces) fingerprint on their head, which is the part
    # that identifies the failure; the tail is usually frame noise.
    return text[:512]


def fingerprint(source: str, message: str, *, scope: str = "") -> str:
    """Stable 16-hex-char signature for an error.

    `scope` narrows the grouping — a service name, task name, or error code.
    Two identical messages from different services are different problems.
    """
    key = f"{source}|{scope}|{normalize(message)}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
