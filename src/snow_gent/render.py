"""Render deployment templates from a single variables file.

Every Snowflake identifier this project touches — role, warehouse, database,
schema, compute pool, image repository, service, notification integration — is
declared once in `deployment.yml` and substituted into the SQL and the service
spec from there. Renaming the database becomes a one-line edit rather than a
grep across eight files and a hope that you caught every occurrence.

Template syntax is `<% dotted.path %>`, chosen because it collides with nothing
in SQL — `$$` delimits procedure bodies, `%(name)s` is the connector's bind
syntax, and `${...}` shows up in shell blocks. It also matches the Snowflake
CLI's own templating convention.

Unknown variables are a hard error. A template that silently renders `<% typo %>`
into production SQL is exactly the failure this module exists to prevent.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

TOKEN = re.compile(r"<%\s*([a-zA-Z_][\w.]*)\s*%>")

TEMPLATE_SUFFIX = ".tmpl"

# Templates for `snow app deploy`. Rendered beside the sources they bundle
# rather than into build/ — see render_all for why that exception exists.
APP_TEMPLATE_DIR = "deploy"

# Variables the agent process reads from its environment, and where each one
# comes from in deployment.yml. Rendering the container env and the local dev
# env from the same mapping is what keeps `make run-once` and the deployed
# service honestly identical.
ENV_MAP: dict[str, str] = {
    "SNOW_GENT_DATABASE": "agent.database",
    "SNOW_GENT_SCHEMA": "agent.schema",
    "SNOW_GENT_WAREHOUSE": "agent.warehouse",
    "SNOW_GENT_ROLE": "agent.role",
    "SNOW_GENT_EVENT_TABLE": "telemetry.event_table",
    "SNOW_GENT_SOURCES": "telemetry.sources",
    "SNOW_GENT_CORTEX_MODEL": "cortex.model",
    "SNOW_GENT_EMBED_MODEL": "cortex.embed_model",
    "SNOW_GENT_NOTIFICATION_INTEGRATION": "notification.integration",
    "SNOW_GENT_ALERT_RECIPIENTS": "notification.recipients_csv",
    "SNOW_GENT_POLL_INTERVAL_SECONDS": "behavior.poll_interval_seconds",
    "SNOW_GENT_LOOKBACK_MINUTES": "behavior.lookback_minutes",
    "SNOW_GENT_MAX_ITERATIONS": "behavior.max_iterations",
    "SNOW_GENT_MAX_GROUPS_PER_RUN": "behavior.max_groups_per_run",
    "SNOW_GENT_MAX_ALERTS_PER_RUN": "behavior.max_alerts_per_run",
    "SNOW_GENT_DEDUPE_WINDOW_MINUTES": "behavior.dedupe_window_minutes",
    "SNOW_GENT_MIN_SEVERITY_TO_ALERT": "behavior.min_severity_to_alert",
    "SNOW_GENT_MAX_SUPPRESS_HOURS": "behavior.max_suppress_hours",
    "SNOW_GENT_MIN_CONFIDENCE_TO_SUPPRESS": "behavior.min_confidence_to_suppress",
    "SNOW_GENT_DRY_RUN": "behavior.dry_run",
    "SNOW_GENT_ADVISOR_TIME_VALUE": "advisor.time_value_credits_per_hour",
    "SNOW_GENT_ADVISOR_MAX_SIZE": "advisor.max_size",
    "SNOW_GENT_HEALTH_PORT": "service.health_port",
}

# Raw variables consumed by _derive rather than referenced in a template. They
# are legitimately "unused" at the template level, so the unused-variable check
# must not flag them.
DERIVATION_INPUTS = frozenset(
    {
        "project.name",
        "project.image_tag",
        "snowflake.account",
        "agent.database",
        "agent.schema",
        "service.image_repository",
        "telemetry.event_table_database",
        "telemetry.event_table_schema",
        "telemetry.event_table_name",
        "telemetry.set_account_event_table",
        "notification.recipients",
        "behavior.dry_run",
        "behavior.min_severity_to_alert",
    }
)

REQUIRED_PATHS = (
    "project.name",
    "snowflake.account",
    "agent.role",
    "agent.database",
    "agent.schema",
    "agent.warehouse",
    "cortex.model",
    "cortex.embed_model",
    "notification.integration",
    "compute.pool",
    "service.name",
    "service.image_repository",
)


class RenderError(RuntimeError):
    """Raised for a missing variable, an unknown token, or a malformed file."""


# --------------------------------------------------------------------------
# Loading and deriving
# --------------------------------------------------------------------------


def raw_keys(path: Path) -> set[str]:
    """The keys actually written in the YAML file, before derivation."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return set(_flatten(raw))


def load_vars(path: Path) -> dict[str, Any]:
    """Read deployment.yml, validate it, and add derived values."""
    if not path.exists():
        raise RenderError(
            f"{path} not found. Copy the template from "
            ".claude/skills/configure-deployment/assets/deployment.template.yml, "
            "or run the configure-deployment skill to generate it."
        )
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise RenderError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise RenderError(f"{path} must contain a mapping at the top level")

    flat = _flatten(raw)
    missing = [p for p in REQUIRED_PATHS if not str(flat.get(p, "")).strip()]
    if missing:
        raise RenderError(f"{path} is missing required value(s): {', '.join(missing)}")

    _validate(flat, path)
    return _derive(flat)


def _flatten(node: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(node, dict):
        for key, value in node.items():
            out.update(_flatten(value, f"{prefix}{key}."))
    else:
        out[prefix.rstrip(".")] = node
    return out


def _validate(flat: dict[str, Any], path: Path) -> None:
    severity = str(flat.get("behavior.min_severity_to_alert", "HIGH")).upper()
    valid_sev = {"NOISE", "LOW", "MEDIUM", "HIGH", "CRITICAL"}
    if severity not in valid_sev:
        raise RenderError(
            f"{path}: behavior.min_severity_to_alert must be one of "
            f"{sorted(valid_sev)}, got {severity!r}"
        )

    sources = str(flat.get("telemetry.sources", ""))
    valid_src = {"event_table", "query_history", "task_history"}
    named = {s.strip() for s in sources.split(",") if s.strip()}
    if not named:
        raise RenderError(f"{path}: telemetry.sources must name at least one collector")
    if named - valid_src:
        raise RenderError(
            f"{path}: unknown source(s) {sorted(named - valid_src)}; "
            f"valid: {sorted(valid_src)}"
        )

    _validate_behaviour(flat, path)

    recipients = flat.get("notification.recipients")
    if not isinstance(recipients, list) or not recipients:
        # Dry-run deployments can legitimately have no recipients, but an empty
        # list plus dry_run=false is a deployment that alerts into the void.
        if not _as_bool(flat.get("behavior.dry_run", True)):
            raise RenderError(
                f"{path}: notification.recipients is empty and behavior.dry_run "
                "is false — alerts would have nowhere to go"
            )


def _number(flat: dict[str, Any], key: str, path: Path) -> float | None:
    """A numeric setting, or None when it is not declared at all."""
    raw = flat.get(key)
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise RenderError(f"{path}: {key} must be a number, got {raw!r}") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise RenderError(f"{path}: {key} must be a finite number, got {raw!r}")
    return value


def _validate_behaviour(flat: dict[str, Any], path: Path) -> None:
    """Settings that would quietly make the agent do less than it appears to.

    Refused here rather than at startup. Rendering happens at someone's desk,
    where an error costs a minute; the running agent corrects the same values
    and carries on (see `Config.from_env`), because a monitor that will not
    start is worse than one that is misconfigured. Catching them at this step
    means the corrected path should never be reached by a rendered deployment.
    """
    lookback = _number(flat, "behavior.lookback_minutes", path)
    poll = _number(flat, "behavior.poll_interval_seconds", path)
    if poll is not None and poll < 1:
        raise RenderError(f"{path}: behavior.poll_interval_seconds must be at least 1")
    if lookback is not None and poll is not None and lookback * 60 < poll:
        raise RenderError(
            f"{path}: behavior.lookback_minutes ({lookback:g}m) is shorter than "
            f"behavior.poll_interval_seconds ({poll:g}s), so errors between cycles "
            "would never be read. Raise the lookback or shorten the interval."
        )

    for key in ("behavior.max_iterations", "behavior.max_groups_per_run"):
        value = _number(flat, key, path)
        if value is not None and value < 1:
            # Zero does not fail on its own: the model is simply never called.
            raise RenderError(f"{path}: {key} must be at least 1, got {value:g}")

    _number(flat, "behavior.min_confidence_to_suppress", path)

    time_value = _number(flat, "advisor.time_value_credits_per_hour", path)
    if time_value is not None and time_value < 0:
        raise RenderError(f"{path}: advisor.time_value_credits_per_hour must not be negative")

    max_size = flat.get("advisor.max_size")
    if max_size is not None:
        from .advisor.sizing import SIZES, size_index

        if size_index(str(max_size)) is None:
            raise RenderError(
                f"{path}: advisor.max_size must be one of {list(SIZES)}, got {max_size!r}"
            )


def _derive(flat: dict[str, Any]) -> dict[str, Any]:
    """Compute the values that are error-prone to write by hand."""
    v = dict(flat)

    database = str(v["agent.database"])
    schema = str(v["agent.schema"])
    v["agent.fqn"] = f"{database}.{schema}"

    # Event table. Defaults to a TELEMETRY schema in the agent's own database.
    ev_db = str(v.get("telemetry.event_table_database") or database)
    ev_schema = str(v.get("telemetry.event_table_schema") or "TELEMETRY")
    ev_name = str(v.get("telemetry.event_table_name") or "EVENTS")
    v["telemetry.event_table_database"] = ev_db
    v["telemetry.event_table_schema"] = ev_schema
    v["telemetry.event_table_name"] = ev_name
    v["telemetry.event_table_fqn_schema"] = f"{ev_db}.{ev_schema}"
    v["telemetry.event_table"] = f"{ev_db}.{ev_schema}.{ev_name}"

    # A comment prefix rather than a conditional block: pointing the agent at an
    # existing account-level event table must not re-point the whole account.
    v["telemetry.account_event_table_prefix"] = (
        "" if _as_bool(v.get("telemetry.set_account_event_table", True)) else "-- "
    )

    recipients = v.get("notification.recipients") or []
    if isinstance(recipients, str):
        recipients = [r.strip() for r in recipients.split(",") if r.strip()]
    v["notification.recipients_csv"] = ",".join(recipients)
    v["notification.recipients_sql"] = ", ".join(f"'{r}'" for r in recipients) or "''"

    # Image paths. Snowflake lowercases identifiers in registry URLs, and
    # getting this wrong is the single most common SPCS deployment failure.
    repo_path = "/".join(
        p.lower() for p in (database, schema, str(v["service.image_repository"]))
    )
    image_name = str(v["project.name"]).lower()
    tag = str(v.get("project.image_tag") or "latest")
    account = str(v["snowflake.account"]).lower()

    v["service.repo_path"] = f"/{repo_path}"
    v["service.image_path"] = f"/{repo_path}/{image_name}:{tag}"
    v["service.registry_url"] = f"{account}.registry.snowflakecomputing.com/{repo_path}"
    v["service.image_full"] = f"{v['service.registry_url']}/{image_name}:{tag}"

    # The console is a second image in the same repository. Derived rather than
    # declared for the same reason the agent's is: the lowercasing rule is the
    # single most common way an SPCS deployment fails, and it should be applied
    # in exactly one place.
    console_image = f"{image_name}-console"
    v["console.image_name"] = console_image
    v["console.image_path"] = f"/{repo_path}/{console_image}:{tag}"
    v["console.image_full"] = f"{v['service.registry_url']}/{console_image}:{tag}"

    # Booleans render as the lowercase strings the agent's config parser expects.
    v["behavior.dry_run"] = "true" if _as_bool(v.get("behavior.dry_run", True)) else "false"
    v["behavior.min_severity_to_alert"] = str(
        v.get("behavior.min_severity_to_alert", "HIGH")
    ).upper()

    return v


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def render_text(text: str, values: dict[str, Any], source: str = "<string>") -> str:
    unknown: set[str] = set()

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            unknown.add(key)
            return match.group(0)
        return str(values[key])

    rendered = TOKEN.sub(replace, text)
    if unknown:
        raise RenderError(
            f"{source}: unknown template variable(s) {sorted(unknown)}.\n"
            f"Available: {', '.join(sorted(values))}"
        )
    return rendered


def render_tree(
    templates_dir: Path, out_dir: Path, values: dict[str, Any]
) -> list[Path]:
    """Render every *.tmpl under templates_dir into out_dir, preserving layout."""
    written: list[Path] = []
    templates = sorted(templates_dir.rglob(f"*{TEMPLATE_SUFFIX}"))
    if not templates:
        raise RenderError(f"no {TEMPLATE_SUFFIX} templates found under {templates_dir}")

    for template in templates:
        relative = template.relative_to(templates_dir)
        target = out_dir / relative.with_suffix("")  # strip .tmpl
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            render_text(template.read_text(encoding="utf-8"), values, str(template)),
            encoding="utf-8",
        )
        written.append(target)
        log.debug("rendered %s -> %s", template, target)
    return written


def render_env(values: dict[str, Any]) -> str:
    """The agent's environment, derived from the same variables as the SQL."""
    lines = [
        "# Generated by `snow-gent render` from deployment.yml. Do not edit.",
        "# Credentials are deliberately absent — put those in .env (gitignored).",
        "",
    ]
    for name, path in ENV_MAP.items():
        if path not in values:
            raise RenderError(f"ENV_MAP references unknown variable {path!r}")
        lines.append(f"{name}={values[path]}")
    lines.append("")
    return "\n".join(lines)


def render_all(
    vars_path: Path, templates_dir: Path, out_dir: Path
) -> tuple[list[Path], dict[str, Any]]:
    """Render everything. Templates keep their directory name under out_dir, so
    `sql/*.sql.tmpl` becomes `build/sql/*.sql` and stays applyable in order."""
    values = load_vars(vars_path)
    written = render_tree(templates_dir, out_dir / templates_dir.name, values)

    env_path = out_dir / "agent.env"
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text(render_env(values), encoding="utf-8")
    written.append(env_path)

    # snowflake.yml is the one generated file that cannot live under out_dir.
    # `snow app deploy` treats the directory containing it as the project root
    # and resolves every artifact path from there, so it has to sit beside the
    # sources it bundles. It is generated all the same: gitignored, carrying a
    # do-not-edit header, and regenerated by `make render` like everything else.
    app_template = vars_path.parent / APP_TEMPLATE_DIR / f"snowflake.yml{TEMPLATE_SUFFIX}"
    if app_template.exists():
        app_path = vars_path.parent / "snowflake.yml"
        app_path.write_text(
            render_text(app_template.read_text(encoding="utf-8"), values, str(app_template)),
            encoding="utf-8",
        )
        written.append(app_path)

    return written, values


def unused_variables(templates_dir: Path, vars_path: Path) -> list[str]:
    """Declared but never used — a typo, or config that no longer does anything.

    Checked against the raw YAML keys only. Derived values are computed, not
    declared, and several raw keys feed derivation rather than any template.
    """
    referenced: set[str] = set()
    # Both template trees count. Scanning only sql/ would report every
    # console.* variable as dead config the moment it was added.
    for tree in (templates_dir, vars_path.parent / APP_TEMPLATE_DIR):
        if not tree.is_dir():
            continue
        for template in tree.rglob(f"*{TEMPLATE_SUFFIX}"):
            referenced.update(TOKEN.findall(template.read_text(encoding="utf-8")))
    referenced.update(ENV_MAP.values())
    return sorted(raw_keys(vars_path) - referenced - DERIVATION_INPUTS)
