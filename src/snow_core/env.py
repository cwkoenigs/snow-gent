"""Settings from the environment: typed readers, a clamp, and `.env` loading.

Each piece owns its own settings and reads them with these. What is shared is
only the parsing, because parsing is where the quiet failures are: `float()`
accepts "nan", `min(max(x, lo), hi)` passes it straight through, and a NaN
threshold compares False against everything it was meant to gate.
"""

from __future__ import annotations

import math
import os
from pathlib import Path


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or contradictory."""


def env_str(key: str, default: str | None = None, *, required: bool = False) -> str:
    value = os.environ.get(key, default)
    if required and not value:
        raise ConfigError(f"{key} is required but not set")
    return value or ""


def env_int(key: str, default: int) -> int:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from exc


def env_float(key: str, default: float) -> float:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from exc
    # float() accepts "nan" and "inf". A NaN threshold makes every comparison
    # against it False, which silently disables the guardrail it configures.
    if not math.isfinite(value):
        raise ConfigError(f"{key} must be a finite number, got {raw!r}")
    return value


def env_bool(key: str, default: bool = False) -> bool:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_csv(key: str, default: str = "") -> tuple[str, ...]:
    raw = os.environ.get(key, default) or ""
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def clamp(value: object, low: float, high: float, default: float) -> float:
    """Coerce an untrusted number into [low, high], or `default`.

    Not `min(max(float(x), low), high)`: that expression passes NaN straight
    through, because every comparison against NaN is False. A NaN confidence
    then sails past any `confidence < floor` check — and the JSON a model
    returns can contain NaN, since Python's parser accepts it.
    """
    if isinstance(value, bool):
        # bool is an int subclass; True is not a confidence of 1.0.
        return default
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return min(max(number, low), high)


def load_env_file(path: Path) -> int:
    """Minimal KEY=VALUE loader. Never overrides an already-set variable.

    That rule is what gives every piece the same precedence: the real
    environment (an SPCS service spec) beats a local `.env`, which beats a
    rendered env file — provided the files are loaded in that order, since the
    first to define a key wins.
    """
    if not path.exists():
        return 0
    loaded = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded
