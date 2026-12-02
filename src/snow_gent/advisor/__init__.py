"""The advisor: learns how jobs respond to warehouse size, and recommends.

Separate from the alerting loop on purpose. The agent in `runner.py` watches for
things going wrong; this watches things going *normally* and works out what
normal costs. They share a connection and a schema and nothing else.

The same invariant applies here that applies there, and for the same reason:

    **The model proposes; a human (for now) disposes.**

Nothing in this package changes a warehouse. It reads query history, fits a
model, and writes rows to ADVISOR_RECOMMENDATIONS. Turning a recommendation into
an `ALTER WAREHOUSE` is a deliberate future step that belongs behind
deterministic checks of its own — not a line added to `run.py`.
"""
