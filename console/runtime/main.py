"""Entry point for the Snowflake App Runtime build.

The server-side builder does not run a Dockerfile. It auto-detects a framework
from the bundle root — python:fastapi here — and generates the install and
start commands itself. So the bundle is shaped like an ordinary FastAPI
project: requirements.txt and main.py at the root, with the packages flattened
beside them rather than nested under src/ and console/api/.

Everything below exists to make that flat layout work without changing how the
code is laid out in the repo.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

# Deliberately not .resolve(): `snow app bundle` assembles the bundle out of
# symlinks back into the repo, so resolving would point ROOT at
# console/runtime/ and neither agent.env nor static/ would be found. Snowflake
# downloads real files, where the two are equivalent — but the local bundle is
# how this gets tested, and a check that cannot run locally is not a check.
ROOT = Path(__file__).parent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)-24s %(message)s",
)
logging.getLogger("snowflake.connector").setLevel(logging.WARNING)

# The React bundle is compiled locally by `make console-build` and shipped as
# static files. The python:fastapi template installs Python dependencies and
# will not run npm, so there is no server-side frontend build to rely on.
os.environ.setdefault("SNOW_GENT_CONSOLE_WEB_DIST", str(ROOT / "static"))

# Settings ride along as a rendered file, since the snowflake-app entity has no
# env: block the way an SPCS service spec does. Loaded before the app is built,
# and never overriding anything already present in the real environment.
from snow_gent.__main__ import _load_env_file  # noqa: E402

loaded = _load_env_file(ROOT / "agent.env")
logging.getLogger(__name__).info("loaded %d setting(s) from agent.env", loaded)

from snow_gent_console.app import create_app  # noqa: E402

# The builder's template looks for a module-level `app`.
app = create_app()
