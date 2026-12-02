"""Build the Snowsight dashboard (.dash) over the monitor's views.

Ported from v1's build_dashboard.py, with three changes:

- Every identifier, window and threshold comes from monitor.yml. Tile titles say
  the configured window; the window a fallback source actually covers is in the
  capabilities tile (V_BUILD_STATUS.WINDOW_DAYS), which is the honest place for
  a number that can differ per account.
- The KPI tiles are Snowsight scorecards, each over its own single query. This is
  the form from v1's .dash-parts/ edit — the generator's earlier union-of-four
  form ran every KPI query for every tile, and one failing query blanked all four.
- Output goes to build/, never a hardcoded path.
"""

from __future__ import annotations

from typing import Any

from .config import SYSTEM_LAYER

PIPELINE_LAYERS = ("1-RAW", "2-STAGING", "3-CURATED", "4-CONSUMPTION")

# The values V_OBJECT_INVENTORY's OBJECT_CATEGORY CASE can produce, in the order
# their colours are assigned. A test keeps this in step with the SQL.
OBJECT_CATEGORIES = (
    "Storage", "Logical (views)", "Pipeline", "Ingestion", "Code", "Observability", "Other",
)

# Colour, from the dataviz reference palette, validated with its script
# (validate_palette.js): categorical slots in their fixed, CVD-checked order, and
# a one-hue ordinal ramp for the freshness bands. Domains are fixed below so a
# layer keeps its colour whatever subset of layers the data happens to contain.
# Four light slots sit under 3:1 against white; every chart ships a data table
# (the preview's "Show data"), which is the relief that requires.
CATEGORICAL = ("#257de0", "#f47230", "#00b894", "#f2a600",
               "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
ORDINAL = ("#84b9f3", "#338ced", "#1b64be", "#0e3d7e")  # fresh -> stale
MAX_WAREHOUSES = 7  # the rest fold into "Other", the 8th colour


class _Builder:
    def __init__(self) -> None:
        self.datasources: dict[str, Any] = {}
        self.tabs: list[dict[str, Any]] = []
        self.layout: dict[str, Any] = {}

    def ds(self, ds_id: str, sql: str, cols: list[tuple[str, str]]) -> str:
        if ds_id in self.datasources:
            raise ValueError(f"datasource {ds_id} declared twice")
        self.datasources[ds_id] = {
            "type": "sql",
            "sql": sql.strip(),
            "columns": [{"name": n, "type": t} for n, t in cols],
        }
        return ds_id

    def tab(self, tab_id: str, title: str, tiles: list[tuple[dict, dict]], default=False) -> None:
        self.tabs.append({"tab_id": tab_id, "title": title, "tiles": [t for t, _ in tiles]})
        self.layout[tab_id] = {"positions": {t["tile_id"]: p for t, p in tiles}}
        if default:
            self.layout[tab_id]["meta"] = {"default": True}


def _pos(x: int, y: int, w: int, h: int) -> dict[str, int]:
    return {"x": x, "y": y, "w": w, "h": h}


def _scorecard(tile_id: str, title: str, ds_id: str) -> dict[str, Any]:
    # The spec Snowsight wrote for the working scorecards in v1's .dash-parts/.
    return {
        "tile_id": tile_id, "type": "chart", "title": title, "datasources": [ds_id],
        "spec": {
            "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
            "data": {"name": "values"},
            "usermeta": {"snowflake": {
                "chartType": "scorecard",
                "scorecardConfig": {
                    "currentColumn": "CURRENT_VALUE", "format": "decimal", "decimals": 0,
                    "abbreviate": True, "deltaColorMode": "increasesBetter",
                    "comparisonMode": "manual", "comparisonEnabled": False,
                    "sparklineEnabled": False, "labelEnabled": False, "labelField": "",
                },
                "columnTypes": [{"name": "CURRENT_VALUE", "type": "NUMBER"}],
            }},
        },
    }


def _chart(tile_id: str, title: str, ds_id: str, spec: dict, desc: str | None = None) -> dict:
    tile = {"tile_id": tile_id, "type": "chart", "title": title, "datasources": [ds_id],
            "spec": spec}
    if desc:
        tile["description"] = desc
    return tile


def _table(tile_id: str, title: str, ds_id: str, desc: str | None = None) -> dict:
    tile = {"tile_id": tile_id, "type": "table", "title": title, "datasources": [ds_id]}
    if desc:
        tile["description"] = desc
    return tile


def _colors(domain: list[str] | tuple[str, ...], palette: tuple[str, ...]) -> dict[str, Any]:
    if len(domain) > len(palette):
        raise ValueError(f"{len(domain)} classes for {len(palette)} colours: {domain}")
    return {"domain": list(domain), "range": list(palette[: len(domain)])}


def _stacked(x: str, y: str, color: str, ytitle: str, scale: dict[str, Any],
             x_domain: list[str] | None = None) -> dict[str, Any]:
    # Horizontal labels: Vega-Lite turns nominal x labels 90° by default, and a
    # layer name read sideways is the one thing on these charts people look up.
    # MAX_LAYERS / the category list keep the bands wide enough to fit them.
    x_enc: dict[str, Any] = {"field": x, "type": "nominal", "title": None,
                             "axis": {"labelAngle": 0}}
    if x_domain:
        x_enc["sort"] = x_domain
    return {"mark": {"type": "bar", "tooltip": True}, "encoding": {
        "x": x_enc,
        "y": {"field": y, "type": "quantitative", "aggregate": "sum", "title": ytitle},
        "color": {"field": color, "type": "nominal", "scale": scale}}}


def build(values: dict[str, Any]) -> dict[str, Any]:
    s = f"{values['monitor.fqn']}."
    nosys = f"FUNCTIONAL_LAYER <> '{SYSTEM_LAYER}'"
    cost_days = values["windows.cost_days"]
    task_days = values["windows.task_days"]
    query_days = values["windows.query_days"]
    usage_days = values["windows.usage_days"]
    dormant = values["security.dormant_days"]
    aging = values["freshness.aging_days"]
    pipeline = ", ".join(f"'{layer}'" for layer in PIPELINE_LAYERS)
    layers = list(values["layers.names"])
    freshness = [values[f"freshness.{k}_label"] for k in ("fresh", "recent", "aging", "stale")]
    window_note = "Where a fallback source keeps less history, V_BUILD_STATUS.WINDOW_DAYS says so."

    b = _Builder()
    kpi = [("CURRENT_VALUE", "NUMBER")]

    # ---------------- datasources ----------------
    b.ds("ds-kpi-objects", f"""
SELECT COUNT(*) AS CURRENT_VALUE
FROM {s}V_OBJECT_INVENTORY
WHERE
    {nosys}""", kpi)
    b.ds("ds-kpi-credits", f"""
SELECT ROUND(SUM(CREDITS), 0) AS CURRENT_VALUE
FROM {s}V_WAREHOUSE_CREDITS_DAILY""", kpi)
    b.ds("ds-kpi-task-fail", f"""
SELECT COALESCE(SUM(FAILURES), 0) AS CURRENT_VALUE
FROM {s}V_TASK_RUNS""", kpi)
    # Snowflake MFA guards password sign-in, so the risk is an admin who *can*
    # sign in with a password and has no second factor (CIS Snowflake 1.4). An
    # SSO-only or key-pair admin has no password to protect; counting them made
    # this tile cry wolf. Fails closed: an unknown HAS_PASSWORD counts as a password.
    pw_no_mfa = "COALESCE(HAS_PASSWORD, TRUE) AND NOT COALESCE(HAS_MFA, FALSE)"
    b.ds("ds-kpi-nomfa", f"""
SELECT COUNT(*) AS CURRENT_VALUE
FROM {s}V_USERS
WHERE
    ADMIN_ROLES IS NOT NULL
    AND {pw_no_mfa}
    AND NOT COALESCE(DISABLED, FALSE)""", kpi)
    b.ds("ds-build-status", f"""
SELECT
    VIEW_NAME,
    SOURCE_USED,
    WINDOW_DAYS,
    IS_DEGRADED,
    TO_UPGRADE,
    FALLBACK_REASONS,
    BUILT_BY_ROLE,
    BUILT_AT
FROM {s}V_BUILD_STATUS
ORDER BY
    IS_DEGRADED DESC,
    VIEW_NAME""", [("VIEW_NAME", "VARCHAR"), ("SOURCE_USED", "VARCHAR"),
                   ("WINDOW_DAYS", "NUMBER"), ("IS_DEGRADED", "BOOLEAN"),
                   ("TO_UPGRADE", "VARCHAR"), ("FALLBACK_REASONS", "VARCHAR"),
                   ("BUILT_BY_ROLE", "VARCHAR"), ("BUILT_AT", "TIMESTAMP_LTZ")])
    b.ds("ds-layer-category", f"""
SELECT
    FUNCTIONAL_LAYER AS LAYER,
    OBJECT_CATEGORY AS CATEGORY,
    COUNT(*) AS OBJECTS
FROM {s}V_OBJECT_INVENTORY
WHERE
    {nosys}
GROUP BY
    1,
    2""", [("LAYER", "VARCHAR"), ("CATEGORY", "VARCHAR"), ("OBJECTS", "NUMBER")])
    b.ds("ds-freshness", f"""
SELECT
    FUNCTIONAL_LAYER AS LAYER,
    FRESHNESS,
    COUNT(*) AS TABLES
FROM {s}V_OBJECT_INVENTORY
WHERE
    {nosys}
    AND FRESHNESS <> 'N/A'
GROUP BY
    1,
    2""", [("LAYER", "VARCHAR"), ("FRESHNESS", "VARCHAR"), ("TABLES", "NUMBER")])
    b.ds("ds-owner-kind", f"""
SELECT
    OWNER_KIND,
    COUNT(*) AS OBJECTS
FROM {s}V_OBJECT_INVENTORY
WHERE
    {nosys}
GROUP BY
    1""", [("OWNER_KIND", "VARCHAR"), ("OBJECTS", "NUMBER")])
    b.ds("ds-schema-catalog", f"""
SELECT
    DATABASE_NAME AS DB,
    SCHEMA_NAME AS SCH,
    FUNCTIONAL_LAYER AS LAYER,
    LISTAGG(DISTINCT OWNER_ROLE, ', ') AS OWNERS,
    COUNT(*) AS OBJECTS,
    ROUND(SUM(BYTES) / POWER(1024, 3), 2) AS GB,
    MAX(LAST_ALTERED) AS LAST_CHANGE
FROM {s}V_OBJECT_INVENTORY
WHERE
    {nosys}
GROUP BY
    1,
    2,
    3
ORDER BY
    LAYER,
    DB,
    SCH""", [("DB", "VARCHAR"), ("SCH", "VARCHAR"), ("LAYER", "VARCHAR"), ("OWNERS", "VARCHAR"),
             ("OBJECTS", "NUMBER"), ("GB", "NUMBER"), ("LAST_CHANGE", "TIMESTAMP_LTZ")])
    b.ds("ds-task-runs", f"""
SELECT
    TASK_FQN,
    RUNS,
    FAILURES,
    LAST_STATE,
    LAST_RUN,
    LAST_ERROR
FROM {s}V_TASK_RUNS
ORDER BY
    FAILURES DESC,
    RUNS DESC""", [("TASK_FQN", "VARCHAR"), ("RUNS", "NUMBER"), ("FAILURES", "NUMBER"),
                   ("LAST_STATE", "VARCHAR"), ("LAST_RUN", "TIMESTAMP_LTZ"),
                   ("LAST_ERROR", "VARCHAR")])
    b.ds("ds-query-health", f"""
SELECT
    DAY,
    SUM(QUERIES) AS QUERIES,
    SUM(FAILED) AS FAILED
FROM {s}V_QUERY_HEALTH_DAILY
GROUP BY
    DAY""", [("DAY", "DATE"), ("QUERIES", "NUMBER"), ("FAILED", "NUMBER")])
    # The stale band is matched by its prefix, not its full label: the label
    # carries the configured day count, and a filter on the full text would
    # silently match nothing the day someone changes freshness.aging_days.
    b.ds("ds-stale-tables", f"""
SELECT
    OBJECT_FQN,
    FUNCTIONAL_LAYER AS LAYER,
    OWNER_ROLE,
    DAYS_SINCE_CHANGE AS DAYS_IDLE,
    ROW_COUNT AS ROWS_N
FROM {s}V_OBJECT_INVENTORY
WHERE
    {nosys}
    AND FRESHNESS LIKE '4-%'
    AND FUNCTIONAL_LAYER IN ({pipeline})
ORDER BY
    DAYS_IDLE DESC
LIMIT 100""", [("OBJECT_FQN", "VARCHAR"), ("LAYER", "VARCHAR"), ("OWNER_ROLE", "VARCHAR"),
               ("DAYS_IDLE", "NUMBER"), ("ROWS_N", "NUMBER")])
    # The top warehouses by credits keep their own colour; the rest fold into
    # "Other" rather than reuse a colour (a ninth series is never a new hue).
    b.ds("ds-credits-daily", f"""
WITH ranked AS (
    SELECT
        WAREHOUSE_NAME,
        ROW_NUMBER() OVER (ORDER BY SUM(CREDITS) DESC, WAREHOUSE_NAME) AS RN
    FROM {s}V_WAREHOUSE_CREDITS_DAILY
    GROUP BY
        WAREHOUSE_NAME
)
SELECT
    d.DAY,
    IFF(r.RN <= {MAX_WAREHOUSES}, d.WAREHOUSE_NAME, 'Other') AS WAREHOUSE,
    SUM(d.CREDITS) AS CREDITS
FROM {s}V_WAREHOUSE_CREDITS_DAILY d
JOIN ranked r
    ON r.WAREHOUSE_NAME = d.WAREHOUSE_NAME
GROUP BY
    1,
    2""", [("DAY", "DATE"), ("WAREHOUSE", "VARCHAR"), ("CREDITS", "NUMBER")])
    b.ds("ds-storage-db", f"""
SELECT
    DATABASE_NAME AS DB,
    ROUND(ACTIVE_BYTES / POWER(1024, 3), 3) AS ACTIVE_GB,
    ROUND(TIME_TRAVEL_BYTES / POWER(1024, 3), 3) AS TT_GB,
    ROUND(FAILSAFE_BYTES / POWER(1024, 3), 3) AS FAILSAFE_GB
FROM {s}V_STORAGE_BY_DATABASE
ORDER BY
    ACTIVE_GB DESC""", [("DB", "VARCHAR"), ("ACTIVE_GB", "NUMBER"), ("TT_GB", "NUMBER"),
                        ("FAILSAFE_GB", "NUMBER")])
    # Fail closed: with no usage evidence every table has zero reads, and the
    # tile would offer the whole account as cleanup candidates. That happens
    # when V_OBJECT_USAGE is a STUB, and also when ACCESS_HISTORY is readable but
    # empty (an edition that does not populate it) — so the gate is on the data,
    # not on which source the view landed on. Show nothing instead.
    b.ds("ds-unused", f"""
SELECT
    i.OBJECT_FQN,
    i.FUNCTIONAL_LAYER AS LAYER,
    i.OWNER_ROLE,
    ROUND(i.BYTES / POWER(1024, 2), 1) AS MB,
    COALESCE(u.READS, 0) AS READS,
    u.LAST_ACCESS
FROM {s}V_OBJECT_INVENTORY i
LEFT JOIN {s}V_OBJECT_USAGE u
    ON UPPER(u.OBJECT_FQN) = UPPER(i.OBJECT_FQN)
WHERE
    i.{nosys}
    AND i.OBJECT_CATEGORY = 'Storage'
    AND COALESCE(u.READS, 0) = 0
    AND EXISTS (
        SELECT 1
        FROM {s}V_OBJECT_USAGE
    )
ORDER BY
    MB DESC NULLS LAST
LIMIT 100""", [("OBJECT_FQN", "VARCHAR"), ("LAYER", "VARCHAR"), ("OWNER_ROLE", "VARCHAR"),
               ("MB", "NUMBER"), ("READS", "NUMBER"), ("LAST_ACCESS", "TIMESTAMP_LTZ")])
    b.ds("ds-users", f"""
SELECT
    USER_NAME,
    USER_TYPE,
    ADMIN_ROLES,
    HAS_MFA,
    HAS_PASSWORD,
    LAST_SUCCESS_LOGIN AS LAST_LOGIN,
    CASE
        WHEN ADMIN_ROLES IS NOT NULL AND {pw_no_mfa} THEN 'Admin password, no MFA'
        WHEN USER_TYPE IN ('SERVICE', 'LEGACY_SERVICE') AND HAS_PASSWORD
            THEN 'Service user with password'
        WHEN LAST_SUCCESS_LOGIN IS NULL
             OR LAST_SUCCESS_LOGIN < DATEADD(day, -{dormant}, CURRENT_TIMESTAMP())
            THEN 'Dormant {dormant}d+'
        ELSE 'OK'
    END AS RISK
FROM {s}V_USERS
WHERE
    NOT COALESCE(DISABLED, FALSE)
ORDER BY
    RISK = 'OK',
    RISK,
    USER_NAME""", [("USER_NAME", "VARCHAR"), ("USER_TYPE", "VARCHAR"),
                   ("ADMIN_ROLES", "VARCHAR"), ("HAS_MFA", "BOOLEAN"),
                   ("HAS_PASSWORD", "BOOLEAN"), ("LAST_LOGIN", "TIMESTAMP_LTZ"),
                   ("RISK", "VARCHAR")])
    b.ds("ds-roles", f"""
SELECT
    ROLE_NAME,
    IS_ADMIN_ROLE,
    USERS,
    OWNED_OBJECTS,
    PRIVILEGES,
    INHERITED_ROLES
FROM {s}V_ROLE_GRANTS
ORDER BY
    OWNED_OBJECTS DESC""", [("ROLE_NAME", "VARCHAR"), ("IS_ADMIN_ROLE", "BOOLEAN"),
                            ("USERS", "NUMBER"), ("OWNED_OBJECTS", "NUMBER"),
                            ("PRIVILEGES", "NUMBER"), ("INHERITED_ROLES", "NUMBER")])

    # ---------------- tabs ----------------
    b.tab("overview", "Overview", [
        (_scorecard("kpi-objects", "Monitored objects", "ds-kpi-objects"), _pos(0, 0, 3, 2)),
        (_scorecard("kpi-credits", f"Warehouse credits ({cost_days}d)", "ds-kpi-credits"),
         _pos(3, 0, 3, 2)),
        (_scorecard("kpi-task-fail", f"Task failures ({task_days}d)", "ds-kpi-task-fail"),
         _pos(6, 0, 3, 2)),
        (_scorecard("kpi-nomfa", "Admins with a password, no MFA", "ds-kpi-nomfa"),
         _pos(9, 0, 3, 2)),
        (_chart("layer-category", "Objects by functional layer and category", "ds-layer-category",
                _stacked("LAYER", "OBJECTS", "CATEGORY", "Objects",
                         _colors(OBJECT_CATEGORIES, CATEGORICAL), layers)), _pos(0, 2, 7, 4)),
        (_table("build-status", "Monitor capabilities (source each view resolved to)",
                "ds-build-status",
                f"Degraded views first; TO_UPGRADE names the grant that fixes each. Re-run "
                f"CALL {values['monitor.fqn']}.SETUP() after grants change. STUB means this "
                f"role cannot see that data."), _pos(7, 2, 5, 4)),
    ], default=True)
    b.tab("inventory", "Inventory & Ownership", [
        # Bars, not v1's pie: the parts are compared, and lengths compare where
        # angles do not. One series, so one colour and no legend.
        (_chart("owner-kind", "Objects by owner kind", "ds-owner-kind", {
            "mark": {"type": "bar", "tooltip": True}, "encoding": {
                "y": {"field": "OWNER_KIND", "type": "nominal", "sort": "-x", "title": None},
                "x": {"field": "OBJECTS", "type": "quantitative", "title": "Objects"}}}),
         _pos(0, 0, 4, 4)),
        (_chart("layer-category-2", "Category mix per layer", "ds-layer-category",
                _stacked("CATEGORY", "OBJECTS", "LAYER", "Objects",
                         _colors(layers, CATEGORICAL), list(OBJECT_CATEGORIES))),
         _pos(4, 0, 8, 4)),
        (_table("schema-catalog", "Schema catalog (taxonomy)", "ds-schema-catalog",
                "Layer comes from layers.rules in monitor.yml; 9-UNCLASSIFIED rows need a rule."),
         _pos(0, 4, 12, 5)),
    ])
    b.tab("health", "Health", [
        # Freshness bands are ordered, so they take one hue, light to dark.
        (_chart("freshness", "Table freshness by layer", "ds-freshness",
                _stacked("LAYER", "TABLES", "FRESHNESS", "Tables", _colors(freshness, ORDINAL),
                         layers)), _pos(0, 0, 6, 4)),
        (_chart("query-health", f"Daily failed queries ({query_days}d)", "ds-query-health", {
            "mark": {"type": "bar", "tooltip": True}, "encoding": {
                "x": {"field": "DAY", "type": "temporal"},
                "y": {"field": "FAILED", "type": "quantitative", "title": "Failed queries"}}},
            window_note), _pos(6, 0, 6, 4)),
        (_table("task-runs", f"Task runs ({task_days}d)", "ds-task-runs", window_note),
         _pos(0, 4, 12, 4)),
        (_table("stale-tables", f"Stale pipeline tables (>{aging}d unchanged)", "ds-stale-tables"),
         _pos(0, 8, 12, 4)),
    ])
    b.tab("cost", "Usage & Cost", [
        (_chart("credits-daily", f"Daily credits by warehouse ({cost_days}d)", "ds-credits-daily", {
            "mark": {"type": "bar", "tooltip": True}, "encoding": {
                "x": {"field": "DAY", "type": "temporal"},
                "y": {"field": "CREDITS", "type": "quantitative", "aggregate": "sum"},
                "color": {"field": "WAREHOUSE", "type": "nominal",
                          "scale": {"range": list(CATEGORICAL)}}}}, window_note),
         _pos(0, 0, 7, 4)),
        (_table("storage-db", "Storage by database (GB)", "ds-storage-db"), _pos(7, 0, 5, 4)),
        (_table("unused", f"Tables with no reads in {usage_days} days (cleanup candidates)",
                "ds-unused",
                "Based on ACCESS_HISTORY (Enterprise Edition). Empty, rather than listing "
                "every table, when there is no access history to judge by."),
         _pos(0, 4, 12, 5)),
    ])
    b.tab("security", "Security", [
        (_table("users", "Users and risk flags", "ds-users",
                f"Admin roles: {', '.join(values['security.admin_roles'])}. MFA applies to "
                "password sign-in; SSO users get it from the identity provider."),
         _pos(0, 0, 12, 5)),
        (_table("roles", "Roles: reach and ownership", "ds-roles"), _pos(0, 5, 12, 5)),
    ])

    return {
        "version": 2,
        "title": values["dashboard.title"],
        "datasources": b.datasources,
        "layout": b.layout,
        "tabs": b.tabs,
    }
