"""How localclean starts its own commands in a separate process.

The dashboard, the menu bar, SmartScan's "execute P1" step and the
`bin/localclean` launcher all run commands this way, so there is one rule:

    <python> -P -m localclean <command> ...

`-P` (Python 3.11+) stops Python from looking in the current folder first.
Without it, running from your home folder would find `~/localclean` (the
reports folder) before the real package and fail to start.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Union


def cli_command(python: Union[str, Path] = sys.executable) -> List[str]:
    """The start of a command line that runs the localclean CLI with `python`."""
    return [str(python), "-P", "-m", "localclean"]
