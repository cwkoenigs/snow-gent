"""The pieces of this repo stay separable, and this is what keeps them so.

Five things live here: a shared core, the agent, the advisor, the
infrastructure monitor, and the console. They are in one repo because they are
deployed together and change together — not because they are one program.
Each is meant to be liftable into a repo of its own by moving its folder.

That only stays true if nothing reaches across. One convenient import — the
advisor borrowing the agent's config, say — and two pieces fail together for a
reason that has nothing to do with either. That exact coupling once meant a
typo in a sizing setting could stop the alerting service.

So the rule is checked, not remembered:

    core        imports none of the pieces
    each piece  imports core, and no other piece

with two exceptions, both in the console and both written out below.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

# Top-level package name -> where its source and its tests live.
PIECES: dict[str, list[Path]] = {
    "snow_core": [REPO / "src/snow_core"],
    "snow_gent": [REPO / "src/snow_gent", REPO / "tests"],
    "snow_advisor": [REPO / "advisor/snow_advisor", REPO / "advisor/tests"],
    "imon": [REPO / "infra_monitor/v2/imon", REPO / "infra_monitor/v2/tests"],
    "snow_gent_console": [
        REPO / "console/api/snow_gent_console",
        REPO / "console/api/tests",
    ],
}

# What each piece may import from the others. Everything may import itself.
ALLOWED: dict[str, set[str]] = {
    "snow_core": set(),
    "snow_gent": {"snow_core"},
    "snow_advisor": {"snow_core"},
    "imon": {"snow_core"},
    # The console is the agent's UI. It reads the agent's settings (where its
    # tables are, the poll interval health is judged against) and nothing else
    # of the agent's — see CONSOLE_MAY_IMPORT_FROM_AGENT.
    "snow_gent_console": {"snow_core", "snow_gent"},
}

# The console may import the agent's *configuration* only: never the runner,
# the memory layer, or anything that acts.
CONSOLE_MAY_IMPORT_FROM_AGENT = {"snow_gent.config"}

# Demo mode builds its advisor rows by running the real sizing model over the
# simulated fleet, so they are what the learner actually produces. It is a
# development tool, not on the served path. The app proper knows the advisor
# by its tables alone.
EXTRA: dict[str, set[str]] = {
    "console/api/snow_gent_console/demo.py": {"snow_advisor"},
}


def _imports(path: Path) -> set[str]:
    """Every absolute module a file imports, as dotted names."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
    return found


def _files() -> list[tuple[str, Path]]:
    out = []
    for piece, roots in PIECES.items():
        for root in roots:
            out += [(piece, p) for p in sorted(root.rglob("*.py")) if ".venv" not in p.parts]
    return out


def test_every_piece_has_source_to_check():
    """A renamed folder must fail here, not silently check nothing."""
    for piece, roots in PIECES.items():
        assert any(root.is_dir() and any(root.rglob("*.py")) for root in roots), piece


@pytest.mark.parametrize(
    "piece, path", _files(), ids=lambda v: str(v.relative_to(REPO)) if isinstance(v, Path) else v
)
def test_no_piece_imports_another(piece: str, path: Path):
    relative = str(path.relative_to(REPO))
    allowed = ALLOWED[piece] | {piece} | EXTRA.get(relative, set())

    for module in _imports(path):
        top = module.split(".")[0]
        if top not in PIECES:
            continue   # the standard library and third-party packages
        assert top in allowed, (
            f"{relative} imports {module}. {piece} may only import "
            f"{sorted(ALLOWED[piece]) or 'nothing from the other pieces'}. If two pieces "
            "need the same thing, it belongs in snow_core; if one needs the other's "
            "data, it reads the other's tables."
        )
        if piece == "snow_gent_console" and top == "snow_gent":
            assert module in CONSOLE_MAY_IMPORT_FROM_AGENT, (
                f"{relative} imports {module}. The console may read the agent's "
                "configuration and nothing else of the agent's."
            )


def test_the_core_does_not_know_what_it_is_shared_by():
    """Not just imports: the shared code must not name the pieces at all, or
    it has quietly become one of them."""
    for path in sorted((REPO / "src/snow_core").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        for piece in ("snow_gent", "snow_advisor", "imon", "snow_gent_console"):
            assert piece not in names, f"{path.name} refers to {piece}"


def test_the_agent_runs_without_the_advisor_installed():
    """The alerting loop is the thing that must keep working. Nothing it
    imports, however indirectly, may pull in another piece."""
    import subprocess
    import sys

    code = (
        "import sys, importlib\n"
        "import snow_gent.__main__, snow_gent.runner, snow_gent.server\n"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in "
        "('snow_advisor', 'imon', 'snow_gent_console'))\n"
        "print(','.join(bad))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True,
        cwd=REPO, env={"PYTHONPATH": f"{REPO / 'src'}:{REPO / 'advisor'}", "PATH": ""},
    )
    assert out.stdout.strip() == "", f"importing the agent loaded: {out.stdout.strip()}"
