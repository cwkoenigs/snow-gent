"""Generates infra_monitor.dash from the INFRA_MONITOR.CORE.V_* views."""
import json

S = "INFRA_MONITOR.CORE."
NOSYS = "FUNCTIONAL_LAYER <> '0-SYSTEM'"
ds, tabs, layout = {}, [], {}


def d(id_, sql, cols):
    ds[id_] = {"type": "sql", "sql": sql.strip(), "columns": [{"name": n, "type": t} for n, t in cols]}


def kpi(tile_id, title, ds_id):
    # Single-value table tile (scorecard tiles did not render in this Snowsight)
    return {"tile_id": tile_id, "type": "table", "title": title, "datasources": [ds_id], "spec": {
        "columns": [{"field": "VALUE", "format": {"number": {"precision": 0, "thousands_sep": True}}}]}}


def kpi_ds(ds_id, metric_no):
    d(ds_id, f"""
SELECT VALUE
FROM ({ds['ds-key-metrics']['sql']})
WHERE
    N = {metric_no}""", [("VALUE", "NUMBER")])


def chart(tile_id, title, ds_id, spec, desc=None):
    t = {"tile_id": tile_id, "type": "chart", "title": title, "datasources": [ds_id], "spec": spec}
    if desc:
        t["description"] = desc
    return t


def table(tile_id, title, ds_id, desc=None):
    t = {"tile_id": tile_id, "type": "table", "title": title, "datasources": [ds_id]}
    if desc:
        t["description"] = desc
    return t


def tab(tab_id, title, tiles_pos, default=False):
    tabs.append({"tab_id": tab_id, "title": title, "tiles": [t for t, _ in tiles_pos]})
    layout[tab_id] = {"positions": {t["tile_id"]: p for t, p in tiles_pos}}
    if default:
        layout[tab_id]["meta"] = {"default": True}


def P(x, y, w, h):
    return {"x": x, "y": y, "w": w, "h": h}


# ---------------- datasources ----------------
d("ds-key-metrics", f"""
SELECT
    1 AS N,
    'Monitored objects (excl. system)' AS METRIC,
    COUNT(*) AS VALUE
FROM {S}V_OBJECT_INVENTORY
WHERE
    {NOSYS}
UNION ALL
SELECT
    2,
    'Warehouse credits (30d)',
    ROUND(SUM(CREDITS), 0)
FROM {S}V_WAREHOUSE_CREDITS_DAILY
WHERE
    DAY >= DATEADD(day, -30, CURRENT_DATE())
UNION ALL
SELECT
    3,
    'Task failures (7d)',
    COALESCE(SUM(FAILURES), 0)
FROM {S}V_TASK_RUNS_7D
UNION ALL
SELECT
    4,
    'Admin users without MFA',
    COUNT(*)
FROM {S}V_USERS
WHERE
    ADMIN_ROLES IS NOT NULL
    AND NOT COALESCE(HAS_MFA, FALSE)
    AND NOT COALESCE(DISABLED, FALSE)
ORDER BY
    N""", [("N", "NUMBER"), ("METRIC", "VARCHAR"), ("VALUE", "NUMBER")])
for i, k in enumerate(["ds-kpi-objects", "ds-kpi-credits", "ds-kpi-task-fail", "ds-kpi-nomfa"], 1):
    kpi_ds(k, i)
del ds["ds-key-metrics"]  # only used as the source for the four KPI tiles
d("ds-build-status", f"""
SELECT
    VIEW_NAME,
    SOURCE_USED,
    FALLBACK_REASONS,
    BUILT_BY_ROLE,
    BUILT_AT
FROM {S}V_BUILD_STATUS
ORDER BY
    VIEW_NAME""", [("VIEW_NAME", "VARCHAR"), ("SOURCE_USED", "VARCHAR"), ("FALLBACK_REASONS", "VARCHAR"),
                   ("BUILT_BY_ROLE", "VARCHAR"), ("BUILT_AT", "TIMESTAMP_LTZ")])
d("ds-layer-category", f"""
SELECT
    FUNCTIONAL_LAYER AS LAYER,
    OBJECT_CATEGORY AS CATEGORY,
    COUNT(*) AS OBJECTS
FROM {S}V_OBJECT_INVENTORY
WHERE
    {NOSYS}
GROUP BY
    1,
    2""", [("LAYER", "VARCHAR"), ("CATEGORY", "VARCHAR"), ("OBJECTS", "NUMBER")])
d("ds-freshness", f"""
SELECT
    FUNCTIONAL_LAYER AS LAYER,
    FRESHNESS,
    COUNT(*) AS TABLES
FROM {S}V_OBJECT_INVENTORY
WHERE
    {NOSYS}
    AND FRESHNESS <> 'N/A'
GROUP BY
    1,
    2""", [("LAYER", "VARCHAR"), ("FRESHNESS", "VARCHAR"), ("TABLES", "NUMBER")])
d("ds-owner-kind", f"""
SELECT
    OWNER_KIND,
    COUNT(*) AS OBJECTS
FROM {S}V_OBJECT_INVENTORY
WHERE
    {NOSYS}
GROUP BY
    1""", [("OWNER_KIND", "VARCHAR"), ("OBJECTS", "NUMBER")])
d("ds-schema-catalog", f"""
SELECT
    DATABASE_NAME AS DB,
    SCHEMA_NAME AS SCH,
    FUNCTIONAL_LAYER AS LAYER,
    LISTAGG(DISTINCT OWNER_ROLE, ', ') AS OWNERS,
    COUNT(*) AS OBJECTS,
    ROUND(SUM(BYTES) / POWER(1024, 3), 2) AS GB,
    MAX(LAST_ALTERED) AS LAST_CHANGE
FROM {S}V_OBJECT_INVENTORY
WHERE
    {NOSYS}
GROUP BY
    1,
    2,
    3
ORDER BY
    LAYER,
    DB,
    SCH""", [("DB", "VARCHAR"), ("SCH", "VARCHAR"), ("LAYER", "VARCHAR"), ("OWNERS", "VARCHAR"),
             ("OBJECTS", "NUMBER"), ("GB", "NUMBER"), ("LAST_CHANGE", "TIMESTAMP_LTZ")])
d("ds-task-runs", f"""
SELECT
    TASK_FQN,
    RUNS,
    FAILURES,
    LAST_STATE,
    LAST_RUN,
    LAST_ERROR
FROM {S}V_TASK_RUNS_7D
ORDER BY
    FAILURES DESC,
    RUNS DESC""", [("TASK_FQN", "VARCHAR"), ("RUNS", "NUMBER"), ("FAILURES", "NUMBER"), ("LAST_STATE", "VARCHAR"),
                   ("LAST_RUN", "TIMESTAMP_LTZ"), ("LAST_ERROR", "VARCHAR")])
d("ds-query-health", f"""
SELECT
    DAY,
    SUM(QUERIES) AS QUERIES,
    SUM(FAILED) AS FAILED
FROM {S}V_QUERY_HEALTH_DAILY
GROUP BY
    DAY""", [("DAY", "DATE"), ("QUERIES", "NUMBER"), ("FAILED", "NUMBER")])
d("ds-stale-tables", f"""
SELECT
    OBJECT_FQN,
    FUNCTIONAL_LAYER AS LAYER,
    OWNER_ROLE,
    DAYS_SINCE_CHANGE AS DAYS_IDLE,
    ROW_COUNT AS ROWS_N
FROM {S}V_OBJECT_INVENTORY
WHERE
    {NOSYS}
    AND FRESHNESS = '4-STALE (>30d)'
    AND FUNCTIONAL_LAYER IN ('1-RAW', '2-STAGING', '3-CURATED', '4-CONSUMPTION')
ORDER BY
    DAYS_IDLE DESC
LIMIT 100""", [("OBJECT_FQN", "VARCHAR"), ("LAYER", "VARCHAR"), ("OWNER_ROLE", "VARCHAR"),
               ("DAYS_IDLE", "NUMBER"), ("ROWS_N", "NUMBER")])
d("ds-credits-daily", f"""
SELECT
    DAY,
    WAREHOUSE_NAME AS WAREHOUSE,
    CREDITS
FROM {S}V_WAREHOUSE_CREDITS_DAILY
WHERE
    DAY >= DATEADD(day, -30, CURRENT_DATE())""", [("DAY", "DATE"), ("WAREHOUSE", "VARCHAR"), ("CREDITS", "NUMBER")])
d("ds-storage-db", f"""
SELECT
    DATABASE_NAME AS DB,
    ROUND(ACTIVE_BYTES / POWER(1024, 3), 3) AS ACTIVE_GB,
    ROUND(TIME_TRAVEL_BYTES / POWER(1024, 3), 3) AS TT_GB,
    ROUND(FAILSAFE_BYTES / POWER(1024, 3), 3) AS FAILSAFE_GB
FROM {S}V_STORAGE_BY_DATABASE
ORDER BY
    ACTIVE_GB DESC""", [("DB", "VARCHAR"), ("ACTIVE_GB", "NUMBER"), ("TT_GB", "NUMBER"), ("FAILSAFE_GB", "NUMBER")])
d("ds-unused", f"""
SELECT
    i.OBJECT_FQN,
    i.FUNCTIONAL_LAYER AS LAYER,
    i.OWNER_ROLE,
    ROUND(i.BYTES / POWER(1024, 2), 1) AS MB,
    COALESCE(u.READS, 0) AS READS_30D,
    u.LAST_ACCESS
FROM {S}V_OBJECT_INVENTORY i
LEFT JOIN {S}V_OBJECT_USAGE_30D u
    ON UPPER(u.OBJECT_FQN) = UPPER(i.OBJECT_FQN)
WHERE
    i.{NOSYS}
    AND i.OBJECT_CATEGORY = 'Storage'
    AND COALESCE(u.READS, 0) = 0
ORDER BY
    MB DESC NULLS LAST
LIMIT 100""", [("OBJECT_FQN", "VARCHAR"), ("LAYER", "VARCHAR"), ("OWNER_ROLE", "VARCHAR"), ("MB", "NUMBER"),
               ("READS_30D", "NUMBER"), ("LAST_ACCESS", "TIMESTAMP_LTZ")])
d("ds-users", f"""
SELECT
    USER_NAME,
    USER_TYPE,
    ADMIN_ROLES,
    HAS_MFA,
    HAS_PASSWORD,
    LAST_SUCCESS_LOGIN AS LAST_LOGIN,
    CASE
        WHEN ADMIN_ROLES IS NOT NULL AND NOT COALESCE(HAS_MFA, FALSE) THEN 'Admin without MFA'
        WHEN USER_TYPE IN ('SERVICE', 'LEGACY_SERVICE') AND HAS_PASSWORD THEN 'Service user with password'
        WHEN LAST_SUCCESS_LOGIN IS NULL OR LAST_SUCCESS_LOGIN < DATEADD(day, -90, CURRENT_TIMESTAMP()) THEN 'Dormant 90d+'
        ELSE 'OK'
    END AS RISK
FROM {S}V_USERS
WHERE
    NOT COALESCE(DISABLED, FALSE)
ORDER BY
    RISK = 'OK',
    RISK,
    USER_NAME""", [("USER_NAME", "VARCHAR"), ("USER_TYPE", "VARCHAR"), ("ADMIN_ROLES", "VARCHAR"),
                   ("HAS_MFA", "BOOLEAN"), ("HAS_PASSWORD", "BOOLEAN"), ("LAST_LOGIN", "TIMESTAMP_LTZ"),
                   ("RISK", "VARCHAR")])
d("ds-roles", f"""
SELECT
    ROLE_NAME,
    IS_ADMIN_ROLE,
    USERS,
    OWNED_OBJECTS,
    PRIVILEGES,
    INHERITED_ROLES
FROM {S}V_ROLE_GRANTS
ORDER BY
    OWNED_OBJECTS DESC""", [("ROLE_NAME", "VARCHAR"), ("IS_ADMIN_ROLE", "BOOLEAN"), ("USERS", "NUMBER"),
                            ("OWNED_OBJECTS", "NUMBER"), ("PRIVILEGES", "NUMBER"), ("INHERITED_ROLES", "NUMBER")])

# ---------------- tabs ----------------
stacked = lambda x, y, c, ytitle: {"mark": "bar", "encoding": {
    "x": {"field": x, "type": "nominal", "title": None},
    "y": {"field": y, "type": "quantitative", "aggregate": "sum", "title": ytitle},
    "color": {"field": c, "type": "nominal"}}}

tab("overview", "Overview", [
    (kpi("kpi-objects", "Monitored objects", "ds-kpi-objects"), P(0, 0, 3, 2)),
    (kpi("kpi-credits", "Warehouse credits (30d)", "ds-kpi-credits"), P(3, 0, 3, 2)),
    (kpi("kpi-task-fail", "Task failures (7d)", "ds-kpi-task-fail"), P(6, 0, 3, 2)),
    (kpi("kpi-nomfa", "Admin users without MFA", "ds-kpi-nomfa"), P(9, 0, 3, 2)),
    (chart("layer-category", "Objects by functional layer and category", "ds-layer-category",
           stacked("LAYER", "OBJECTS", "CATEGORY", "Objects")), P(0, 2, 7, 4)),
    (table("build-status", "Monitor capabilities (source each view resolved to)", "ds-build-status",
           "Re-run CALL INFRA_MONITOR.CORE.SETUP() after role/grant changes. STUB means this role cannot see that data."),
     P(7, 2, 5, 4)),
], default=True)
tab("inventory", "Inventory & Ownership", [
    (chart("owner-kind", "Objects by owner kind", "ds-owner-kind", {
        "mark": {"type": "arc"}, "encoding": {
            "theta": {"field": "OBJECTS", "type": "quantitative"},
            "color": {"field": "OWNER_KIND", "type": "nominal"}},
        "usermeta": {"snowflake": {"chartConfig": {"innerRadius": 0}}}}), P(0, 0, 4, 4)),
    (chart("layer-category-2", "Category mix per layer", "ds-layer-category",
           stacked("CATEGORY", "OBJECTS", "LAYER", "Objects")), P(4, 0, 8, 4)),
    (table("schema-catalog", "Schema catalog (taxonomy)", "ds-schema-catalog",
           "Layer comes from LAYER_RULES regexes; 9-UNCLASSIFIED rows need a rule."), P(0, 4, 12, 5)),
])
tab("health", "Health", [
    (chart("freshness", "Table freshness by layer", "ds-freshness",
           stacked("LAYER", "TABLES", "FRESHNESS", "Tables")), P(0, 0, 6, 4)),
    (chart("query-health", "Daily failed queries (30d)", "ds-query-health", {
        "mark": "bar", "encoding": {
            "x": {"field": "DAY", "type": "temporal"},
            "y": {"field": "FAILED", "type": "quantitative", "title": "Failed queries"}}}), P(6, 0, 6, 4)),
    (table("task-runs", "Task runs (7d)", "ds-task-runs"), P(0, 4, 12, 4)),
    (table("stale-tables", "Stale pipeline tables (>30d unchanged)", "ds-stale-tables"), P(0, 8, 12, 4)),
])
tab("cost", "Usage & Cost", [
    (chart("credits-daily", "Daily credits by warehouse (30d)", "ds-credits-daily", {
        "mark": "bar", "encoding": {
            "x": {"field": "DAY", "type": "temporal"},
            "y": {"field": "CREDITS", "type": "quantitative", "aggregate": "sum"},
            "color": {"field": "WAREHOUSE", "type": "nominal"}}}), P(0, 0, 7, 4)),
    (table("storage-db", "Storage by database (GB)", "ds-storage-db"), P(7, 0, 5, 4)),
    (table("unused", "Tables with no reads in 30 days (cleanup candidates)", "ds-unused",
           "Based on ACCESS_HISTORY; empty if this role cannot read it."), P(0, 4, 12, 5)),
])
tab("security", "Security", [
    (table("users", "Users and risk flags", "ds-users"), P(0, 0, 12, 5)),
    (table("roles", "Roles: reach and ownership", "ds-roles"), P(0, 5, 12, 5)),
])

spec = {"version": 2, "title": "Snowflake Infrastructure Monitor", "datasources": ds, "layout": layout, "tabs": tabs}
with open("/workspace/infra_monitor/infra_monitor.dash", "w") as f:
    json.dump(spec, f, indent=2)
