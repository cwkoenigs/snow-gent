# CLAUDE.md

Guidance for Claude Code working in this repository.

## What this is

A log-monitoring agent that runs inside Snowflake (SPCS), triages errors with
Cortex, alerts via email, and learns from human feedback. See `README.md` for
the overview and `docs/architecture.md` for the component map.

## Commands

```bash
make install    # uv venv + dev deps
make check      # lint + tests + verify templates render — run before finishing
make render     # deployment.yml -> build/
make run-once   # one cycle against a real account (needs .env for credentials)
make sql        # render, then apply build/sql/0*.sql in order
make build      # docker build --platform linux/amd64
```

Always run `make check` before finishing a change.

## Configuration lives in exactly one place

`deployment.yml` declares every Snowflake identifier. `sql/*.sql.tmpl`, the SPCS
service spec, and the agent's environment are all rendered from it by
`render.py` into `build/` (gitignored).

**Never hardcode an identifier into a template, and never edit `build/`.** If a
value belongs to the deployment, add it to `deployment.yml` and reference it as
`<% dotted.path %>`. If it only feeds a derived value rather than appearing in a
template, add it to `DERIVATION_INPUTS` in `render.py` so the unused-variable
check stays honest.

Adding a setting the agent reads means touching four places, and the tests
enforce three of them: the `Config` dataclass and `from_env`, `ENV_MAP` in
`render.py`, `deployment.yml`, and the service spec template.

The template delimiter is `<% %>` because `$$` delimits SQL procedure bodies,
`%(name)s` is the connector's bind syntax, and `${...}` appears in shell blocks.
Do not switch to `string.Template` — it would mangle every `$$`.

## The invariant that matters most

**The model proposes; the harness disposes.**

`agent.py` returns a decision as data. `runner.py` decides what actually
happens, applying the suppression list, severity floor, dedupe window, and
per-run alert cap.

Do not give the agent a tool with external side effects — no `send_alert`, no
DML, no external calls. The agent reads log messages, and log messages can be
written by anything with write access to a table. Every side effect must sit
behind the deterministic checks in `runner.py`, or a crafted log line becomes an
injection vector.

Tools may gather evidence (read-only) or write to the agent's own memory. That
is the whole permitted surface.

The same rule applies to *silencing*, and it is easier to forget because muting
looks passive. `_enforce` gates SUPPRESS on severity, confidence, and prior
alert history, and `_handle_group` clamps every agent-authored mute to
`max_suppress_hours`. Do not let a model write an indefinite suppression: a
suppressed fingerprint short-circuits before inference, so the mistake is
permanent and silent. `tests/test_enforce.py` pins all of it.

## Other load-bearing invariants

**Fingerprints must stay stable.** Changing `fingerprint.py` invalidates every
existing suppression and breaks the link between lessons and the errors they
were learned from. If you must change normalisation, treat it as a migration.

**Credit assignment and retirement stay deterministic.** `reflect.py` phases 1
and 3 are arithmetic on human verdicts. Do not "improve" them by asking the
model to score its own past advice — that removes the only ground truth in the
loop and the system will drift while appearing to learn.

**Fail closed.** When the agent cannot decide — model error, iteration budget
exhausted, malformed output — the fallback is `WATCH`, never `ALERT`. An agent
that pages about its own failures becomes the loudest source of noise on the
platform. `test_agent_contract.py` and `test_agent_loop.py` pin this.

**Tool results must be bounded.** `_truncate_rows` in `tools.py` exists because
one unbounded `SELECT` in a busy window will blow the context and kill the loop
mid-decision.

## Conventions

- Python 3.11+, `uv`, ruff (line length 100).
- Dependencies stay minimal — the connector and PyYAML. This ships as a
  container image; think before adding to it.
- SQL in `sql/` is numbered and idempotent. Re-running should be safe.
- Prompts live in `agent.py` (`SYSTEM_PROMPT`) and `reflect.py`
  (`REFLECT_SYSTEM`). Domain procedure belongs in `skills/`, not in the system
  prompt — the prompt is loaded on every call, skills only when relevant.
- Comments explain *why*, especially for guardrails. A future reader deleting a
  check because it "looks redundant" is the realistic failure mode.

## Adding things

**A log source**: a collector in `collect.py` returning dicts with `source`,
`ts`, `message`, `scope`; register in `_COLLECTORS`; add to `VALID_SOURCES` in
`config.py`.

**A skill**: `skills/<name>/SKILL.md` with `name`, `description`, `when_to_use`
frontmatter. Picked up automatically. Keep the description to one line — it goes
into every prompt.

**A tool**: register a `Tool` in `build_registry`. Read-only or memory-writing
only (see the invariant above).

**Config**: add the field to the `Config` dataclass, read it in `from_env` with a
sensible default, declare it under `behavior:` (or the right section) in
`deployment.yml` *and* in the skill's `deployment.template.yml`, add it to
`ENV_MAP` in `render.py`, and reference it in `sql/06_service.sql.tmpl`.
`test_render.py` will fail if `ENV_MAP` and `config.py` drift apart.

## Testing

Tests must not require a Snowflake connection. Stub the model (see
`StubCortex` in `test_agent_loop.py`) and the memory layer.

The suite deliberately concentrates on the boundaries where things go wrong:
fingerprint stability, the read-only SQL guard against injection and statement
stacking, decision normalisation against adversarial model output, and the loop's
failure paths. New guardrails need a test that proves they fail closed.

## Cortex specifics

- Model IDs are Snowflake's namespace, not Anthropic's, and availability varies
  by cloud region. Never hardcode one — `SNOW_GENT_CORTEX_MODEL` is the knob,
  and `snow-gent doctor` verifies it.
- `CORTEX.COMPLETE` returns different shapes for the string and array forms;
  `_parse_completion` handles both.
- Structured output is not guaranteed across hosted models, which is why
  `extract_json` is tolerant and `complete_json` retries once with a correction.
  Do not replace this with a bare `json.loads`.
- Embeddings are generated in SQL rather than round-tripped through Python —
  sending 768 floats back to the server you just got them from is pure waste.
