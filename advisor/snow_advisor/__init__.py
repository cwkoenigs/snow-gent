"""The advisor: learns how jobs respond to warehouse size, and recommends.

A separate piece of this repo. It shares `snow_core` with the others and
nothing else: its own config file, its own schema, its own command. Where the
agent watches for things going wrong, this watches things going *normally* and
works out what normal costs.

One invariant matters more than the rest:

    **The model proposes; a human (for now) disposes.**

Nothing in this package changes a warehouse. It reads query history, fits a
model, and writes rows to its own tables. Turning a recommendation into an
`ALTER WAREHOUSE` is a deliberate future step that belongs behind
deterministic checks of its own — not a line added to `run.py`.
"""
