"""The advisor's settings, read from the environment.

Its own settings, under its own prefix. The advisor used to borrow the agent's
config, which meant a typo in a sizing setting was a typo in the alerting
service's configuration — two unrelated things failing together because they
shared a dataclass.

Unlike the agent, a bad value here is an error. The agent is a monitor and
must keep running; this is a batch job that someone reads the output of, and a
pass that silently used a different setting from the one written down would be
worse than one that refused to start.
"""

from __future__ import annotations

from dataclasses import dataclass

from snow_core.env import ConfigError, env_float, env_str

from .sizing import SIZES, size_index


@dataclass(frozen=True)
class AdvisorConfig:
    # Where the advisor's own tables live. Also what `snow_core.db.connect` needs.
    database: str
    schema: str
    warehouse: str
    role: str

    # The trade-off, and its ceiling.
    time_value: float
    max_size: str

    def table(self, name: str) -> str:
        return f"{self.database}.{self.schema}.{name}"

    @classmethod
    def from_env(cls) -> AdvisorConfig:
        time_value = env_float("SNOW_ADVISOR_TIME_VALUE", 1.0)
        if time_value < 0:
            raise ConfigError("SNOW_ADVISOR_TIME_VALUE must not be negative")

        max_size = env_str("SNOW_ADVISOR_MAX_SIZE", "2X-Large")
        if size_index(max_size) is None:
            raise ConfigError(
                f"SNOW_ADVISOR_MAX_SIZE must be one of {list(SIZES)}, got {max_size!r}"
            )

        return cls(
            database=env_str("SNOW_ADVISOR_DATABASE", "OBSERVABILITY"),
            schema=env_str("SNOW_ADVISOR_SCHEMA", "ADVISOR"),
            warehouse=env_str("SNOW_ADVISOR_WAREHOUSE", "SNOW_GENT_WH"),
            role=env_str("SNOW_ADVISOR_ROLE", "SNOW_GENT_ROLE"),
            time_value=time_value,
            max_size=max_size,
        )
