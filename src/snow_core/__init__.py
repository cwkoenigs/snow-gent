"""What every piece of this repo is built on, and nothing else.

The agent, the advisor, the infrastructure monitor and the console are separate
things that happen to live together. This package is the part they genuinely
share: how a config file becomes SQL, how settings are read from the
environment, and how a connection is opened.

One rule keeps it shareable: **this package imports nothing from the pieces.**
They depend on it; it does not know they exist. `tests/test_boundaries.py`
enforces that, along with the rule that the pieces do not import each other.
If something here starts needing to know about alerts, warehouse sizes or
layers, it has stopped being shared code and belongs in the piece that needs it.

    templates   `<% dotted.path %>` rendering from one values mapping
    env         typed readers for environment settings, and `.env` loading
    db          the Snowflake connection, a thin query wrapper, the read-only guard
    testing     a database stand-in for tests that must not need a connection
"""
