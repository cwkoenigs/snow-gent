"""Make `imon` importable when pytest runs from the repo root.

infra_monitor/v2 is not part of the installed distribution (it has no business
in the agent's image), so its tests put it on the path themselves. The one
thing it imports from the rest of the repo is `snow_core`, which is installed.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
