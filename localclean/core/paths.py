"""One careful answer to "is this file gone?".

os.path.exists() says False both when a file is missing and when macOS won't
let us look (a locked folder, a privacy block). Offering to remove something
because we couldn't see it is how a working helper gets deleted, so anything
that isn't clearly missing counts as "can't tell".
"""

from __future__ import annotations

import os
from pathlib import Path

EXISTS, GONE, UNKNOWN = "exists", "gone", "unknown"


def path_state(path) -> str:
    """EXISTS, GONE (certainly missing) or UNKNOWN (not allowed to look, disk not connected)."""
    p = Path(str(path))
    try:
        os.stat(p)
        return EXISTS
    except (FileNotFoundError, NotADirectoryError):
        # On an external disk that isn't connected, nothing can be said.
        if len(p.parts) > 2 and p.parts[:2] == ("/", "Volumes") and not os.path.isdir(Path(*p.parts[:3])):
            return UNKNOWN
        return GONE
    except (OSError, ValueError):
        return UNKNOWN


def is_gone(path) -> bool:
    return path_state(path) == GONE
