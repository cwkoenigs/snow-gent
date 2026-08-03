"""Serialisation of what the connector actually returns.

Snowflake's Python connector does not hand back plain ints and floats for
aggregates, and the difference is invisible until a number renders as an
em-dash in the browser. These pin the conversion.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

from snow_gent_console.app import _json_default


def _roundtrip(payload: dict) -> dict:
    return json.loads(json.dumps(payload, default=_json_default))


def test_decimal_survives_as_a_number_not_a_string():
    """AVG() over a NUMBER column comes back as Decimal. Stringifying it ships
    "94608.500000" to a browser expecting a number, and the tile renders a dash."""
    out = _roundtrip({"avg_duration_ms": Decimal("94608.500000")})
    assert out["avg_duration_ms"] == 94608.5
    assert isinstance(out["avg_duration_ms"], float)


def test_integral_decimals_stay_numeric():
    """SUM() over an integer column is still a Decimal, not an int."""
    out = _roundtrip({"alerts_sent": Decimal("3"), "groups_considered": Decimal("4")})
    assert out["alerts_sent"] == 3
    assert out["groups_considered"] == 4
    assert not isinstance(out["alerts_sent"], str)


def test_datetimes_still_serialise():
    out = _roundtrip({"started_at": datetime(2026, 8, 3, 11, 2, 42, tzinfo=UTC)})
    assert out["started_at"].startswith("2026-08-03")


def test_unknown_objects_fall_back_to_str():
    class Opaque:
        def __str__(self) -> str:
            return "opaque"

    assert _roundtrip({"x": Opaque()})["x"] == "opaque"


def test_native_types_are_untouched():
    payload = {"a": 1, "b": 2.5, "c": "text", "d": None, "e": True, "f": [1, 2]}
    assert _roundtrip(payload) == payload
