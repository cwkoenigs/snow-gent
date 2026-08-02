---
name: add-collector
description: Add a new log/error source to snow-gent's collection stage.
---

# Adding a collector

A collector turns one source of failures into flat dicts. Everything downstream
— grouping, fingerprinting, triage, alerting — is source-agnostic, so this is
the only place that needs to know about the new source.

## Steps

1. **Write the function** in `src/snow_gent/collect.py`:

   ```python
   def _collect_pipe_history(
       db: Db, cfg: Config, start: datetime, end: datetime
   ) -> list[dict[str, Any]]:
       rows = db.query(""" ... """, {"start": start, "end": end})
       return [
           {
               "source": "pipe_history",   # required, must match the config name
               "ts": r["TS"],              # required, datetime
               "message": r["MESSAGE"],    # required, the error text
               "scope": r["PIPE_NAME"],    # required, narrows the fingerprint
               # anything else is carried through as evidence
           }
           for r in rows
       ]
   ```

2. **Register it** in `_COLLECTORS`.

3. **Allow it** in both validators: `VALID_SOURCES` in `config.py` (read at
   runtime) and the `valid_src` set in `render.py` (read at render time). Only
   updating one means a source that renders but is rejected at startup, or the
   reverse.

4. **Grant it.** Add whatever `SELECT`/`MONITOR` privilege the source needs to
   `sql/00_setup_roles_warehouse.sql.tmpl`.

5. **Check it** by adding a probe to `_doctor` in `__main__.py`, so a missing
   grant surfaces during setup rather than during an incident.

6. **Document it** in `deployment.yml` and in the `configure-deployment`
   skill's `deployment.template.yml`, under `telemetry.sources`.

## Choosing a scope

`scope` is what stops unrelated errors merging into one fingerprint. Pick the
narrowest thing that identifies *the same problem*:

- Task failures → the fully-qualified task name.
- Query failures → error code plus warehouse.
- Service logs → the service or executable name.

Too broad and one suppression silences several real problems. Too narrow and the
same error never accumulates history.

## Prefer near-real-time sources

Use `INFORMATION_SCHEMA` table functions rather than `ACCOUNT_USAGE` views.
`ACCOUNT_USAGE` lags by up to ~45 minutes, which is useless for alerting.

## Failure behaviour

`collect()` catches per-collector exceptions and continues with the others.
Keep it that way — one source losing a grant must not blind the whole agent.
