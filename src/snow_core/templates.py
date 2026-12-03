"""Template engine: `<% dotted.path %>` tokens filled from one values mapping.

Shared by every piece that renders SQL from a config file. Project-specific
parts — required fields, validation, derived values — stay with the piece
(`snow_gent/render.py`, `imon/config.py`, `snow_advisor/deploy.py`). Keep this
free of anything that knows what is being rendered.

Rules it enforces, each of which exists because the alternative fails quietly:

- **One pass.** Every token is filled by a single regex substitution. A loop of
  `str.replace` would let a value containing `<% other %>` pull in a second,
  unchecked value.
- **Unknown tokens are a hard error.** A template that renders `<% typo %>` into
  production SQL is the failure this module exists to prevent.
- **Lists and mappings do not render.** `str(['A', 'B'])` is valid Python and
  invalid SQL. A list must go through a derived `*_sql` value that quotes it.
- **Reads are tracked.** `Values` records which keys were read, so dead config is
  found by looking, not by keeping a hand-written list of exceptions in sync.

The delimiter is `<% %>` because `$$` delimits SQL procedure bodies, `{NAME}`
is used for runtime placeholders, `%(name)s` is the connector's bind syntax,
and `${...}` appears in shell blocks. Do not switch to `string.Template` — it
would mangle every `$$`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

TOKEN = re.compile(r"<%\s*([a-zA-Z_][\w.]*)\s*%>")
TEMPLATE_SUFFIX = ".tmpl"


class RenderError(RuntimeError):
    """A missing or unknown variable, a malformed file, or a value that cannot render."""


class Values(dict):
    """A dict that remembers which keys were read.

    Only reads through `[]` and `.get()` count; `in` does not, so a template that
    merely checks for a key does not mark it used.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.used: set[str] = set()

    def __getitem__(self, key: str) -> Any:
        self.used.add(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self:
            self.used.add(key)
        return super().get(key, default)


def flatten(node: Any, prefix: str = "") -> dict[str, Any]:
    """Nested mappings to dotted paths. Lists are leaves, not nodes."""
    out: dict[str, Any] = {}
    if isinstance(node, dict):
        for key, value in node.items():
            out.update(flatten(value, f"{prefix}{key}."))
    else:
        out[prefix.rstrip(".")] = node
    return out


def render_text(
    text: str,
    values: dict[str, Any],
    source: str = "<string>",
    extra: dict[str, Any] | None = None,
) -> str:
    """Fill every token in one pass. `extra` holds values local to this text
    (for example one candidate's effective window) and wins over `values`."""
    extra = extra or {}
    unknown: set[str] = set()
    unrenderable: set[str] = set()

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in extra:
            value = extra[key]
        elif key in values:
            value = values[key]
        else:
            unknown.add(key)
            return match.group(0)
        if isinstance(value, (list, dict)):
            unrenderable.add(key)
            return match.group(0)
        return str(value)

    rendered = TOKEN.sub(replace, text)
    if unknown:
        raise RenderError(
            f"{source}: unknown template variable(s) {sorted(unknown)}.\n"
            f"Available: {', '.join(sorted({*values, *extra}))}"
        )
    if unrenderable:
        raise RenderError(
            f"{source}: {sorted(unrenderable)} hold a list or mapping and cannot be "
            "rendered directly; reference a derived *_sql value instead"
        )
    return rendered


def render_templates(templates_dir: Path, values: dict[str, Any]) -> dict[Path, str]:
    """Render every *.tmpl under templates_dir, in memory, keyed by output path
    relative to templates_dir (suffix stripped). Nothing is written, so a caller
    can check every output before any of it reaches disk."""
    templates = sorted(templates_dir.rglob(f"*{TEMPLATE_SUFFIX}"))
    if not templates:
        raise RenderError(f"no {TEMPLATE_SUFFIX} templates found under {templates_dir}")
    return {
        t.relative_to(templates_dir).with_suffix(""): render_text(
            t.read_text(encoding="utf-8"), values, str(t)
        )
        for t in templates
    }


def sql_literal(text: str) -> str:
    """A Snowflake single-quoted string literal.

    Backslash is an escape character inside Snowflake string literals, so it is
    doubled before quotes are; doing it the other way round would double the
    backslash that escapes nothing and leave the quote unescaped.
    """
    return "'" + text.replace("\\", "\\\\").replace("'", "''") + "'"


def unrendered_tokens(text: str) -> list[str]:
    """Anything that still looks like a token after rendering."""
    return TOKEN.findall(text) + (["<%"] if "<%" in TOKEN.sub("", text) else [])


def write_rendered(rendered: dict[Path, str], out_dir: Path) -> list[Path]:
    """Write what `render_templates` produced under out_dir, preserving layout."""
    written: list[Path] = []
    for relative, text in rendered.items():
        target = out_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(target)
    return written
