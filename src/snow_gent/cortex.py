"""Cortex inference and embeddings.

Everything here goes through SQL, so no egress and no API key: the model runs
inside the account and the log data never leaves it. That is the main reason to
pick Cortex over an external provider for this workload.

Model availability varies by cloud region. Verify a model is live before
deploying with:  SELECT SNOWFLAKE.CORTEX.COMPLETE('<model>', 'ping');
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from snow_core.db import Db

log = logging.getLogger(__name__)


class CortexError(RuntimeError):
    pass


@dataclass
class Completion:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class Cortex:
    def __init__(self, db: Db, model: str, embed_model: str) -> None:
        self.db = db
        self.model = model
        self.embed_model = embed_model

    # -- completion --------------------------------------------------------

    def complete(
        self,
        system: str,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> Completion:
        """Call SNOWFLAKE.CORTEX.COMPLETE with a chat-style message array.

        The array form returns a JSON object; the plain-string form returns raw
        text. We always use the array form so the system prompt stays a distinct
        turn rather than being concatenated into the user content.
        """
        payload = [{"role": "system", "content": system}, *messages]
        options = {"temperature": temperature, "max_tokens": max_tokens}

        sql = """
            SELECT SNOWFLAKE.CORTEX.COMPLETE(
                %(model)s,
                PARSE_JSON(%(messages)s),
                PARSE_JSON(%(options)s)
            ) AS RESPONSE
        """
        raw = self.db.scalar(
            sql,
            {
                "model": self.model,
                "messages": json.dumps(payload),
                "options": json.dumps(options),
            },
        )
        if raw is None:
            raise CortexError(f"CORTEX.COMPLETE returned NULL for model {self.model!r}")
        return _parse_completion(raw)

    def complete_json(
        self,
        system: str,
        messages: list[dict[str, str]],
        *,
        max_tokens: int = 4096,
    ) -> dict:
        """Complete and parse the result as a JSON object.

        Cortex does not guarantee strict schema adherence across every hosted
        model, so we extract the outermost JSON object rather than trusting the
        whole response to be clean. One retry with an explicit correction is
        cheaper than failing the run.
        """
        completion = self.complete(system, messages, max_tokens=max_tokens)
        try:
            return extract_json(completion.text)
        except ValueError as first_error:
            log.warning("model returned non-JSON, retrying with correction: %s", first_error)
            retry = self.complete(
                system,
                [
                    *messages,
                    {"role": "assistant", "content": completion.text[:2000]},
                    {
                        "role": "user",
                        "content": (
                            "That was not valid JSON. Reply with the JSON object only — "
                            "no prose, no markdown fence, no trailing commentary."
                        ),
                    },
                ],
                max_tokens=max_tokens,
            )
            return extract_json(retry.text)

    # -- embeddings --------------------------------------------------------

    def embed_sql(self, param_name: str = "text") -> str:
        """SQL fragment producing a VECTOR(FLOAT, 768) from a bind parameter.

        Returned as a fragment rather than a value because embeddings are
        almost always wanted inside a larger statement (an INSERT, or a
        VECTOR_COSINE_SIMILARITY comparison) — round-tripping 768 floats
        through Python just to send them back is pure waste.
        """
        return (
            f"SNOWFLAKE.CORTEX.EMBED_TEXT_768('{self.embed_model}', %({param_name})s)"
        )


def _parse_completion(raw: str) -> Completion:
    """Normalise both response shapes into a Completion."""
    if not isinstance(raw, str):
        raw = str(raw)

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        # Plain-string form (or a model that returned bare text).
        return Completion(text=raw)

    if isinstance(parsed, dict) and "choices" in parsed:
        choices = parsed.get("choices") or []
        if not choices:
            raise CortexError("CORTEX.COMPLETE returned no choices")
        first = choices[0]
        text = first.get("messages") or first.get("message") or first.get("text") or ""
        usage = parsed.get("usage") or {}
        return Completion(
            text=text if isinstance(text, str) else json.dumps(text),
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
        )

    # Valid JSON but not the envelope — the model answered with JSON directly.
    return Completion(text=raw)


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> dict:
    """Pull the first complete JSON object out of a model response.

    Handles the three things models actually do: return clean JSON, wrap it in a
    markdown fence, or bracket it with a sentence of preamble.
    """
    text = text.strip()
    if not text:
        raise ValueError("empty response")

    # Try the response as-is before looking for a fence. A clean JSON reply can
    # itself *contain* a fenced block — a recommended action that quotes a SQL
    # snippet, say — and stripping to the fence first would throw away the
    # valid object and keep the snippet.
    candidates = [text]
    fenced = _FENCE.search(text)
    if fenced:
        candidates.append(fenced.group(1).strip())

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    # Scanning prefers the fenced body: when a model wraps its answer in a
    # fence, braces in the surrounding prose are not the answer.
    for candidate in reversed(candidates):
        found = _scan_for_object(candidate)
        if found is not None:
            return found

    raise ValueError(f"no JSON object found in response: {text[:200]!r}")


def _scan_for_object(text: str) -> dict | None:
    """Find the first balanced `{...}` that parses, respecting string literals."""
    start = text.find("{")
    while start != -1:
        depth, in_string, escaped = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if escaped:
                escaped = False
                continue
            if ch == "\\" and in_string:
                escaped = True
            elif ch == '"':
                in_string = not in_string
            elif not in_string:
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            parsed = json.loads(text[start : i + 1])
                        except json.JSONDecodeError:
                            break
                        if isinstance(parsed, dict):
                            return parsed
                        break
        start = text.find("{", start + 1)
    return None
