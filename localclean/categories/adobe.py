"""
Precise, safe Adobe Creative Cloud cleanup locations.

These are well-known cache and temporary directories that Adobe applications
regenerate. We deliberately avoid anything that could contain user projects,
catalogs, or presets.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Optional

from localclean.core.executor import TrashItem
from localclean.core.scanner import _matches_exclude


SAFE_ADOBE_PATTERNS = [
    # Main cache folders (very large on heavy users)
    "~/Library/Caches/Adobe*",
    "~/Library/Caches/com.adobe.*",

    # Camera Raw cache
    "~/Library/Caches/Adobe Camera Raw*",

    # Common media/preview caches (huge for video/photo users)
    "~/Library/Application Support/Adobe/Common/Media Cache*",
    "~/Library/Application Support/Adobe/Common/PTX*",           # Premiere Pro peak files etc.
    "~/Library/Application Support/Adobe/Common/Plug-ins Cache",

    # Photoshop specific safe caches
    "~/Library/Application Support/Adobe/Adobe Photoshop*/Caches",

    # InDesign
    "~/Library/Caches/Adobe InDesign*",

    # After Effects / Media Encoder render caches (safe to clear)
    "~/Library/Application Support/Adobe/Common/Media Cache Files*",
]

# Explicitly excluded because they can contain user data:
# - ~/Library/Application Support/Adobe/Lightroom*
# - Any catalog files (.lrcat)
# - User presets, brushes, actions, etc.


def expand_adobe_safe_locations() -> List[Path]:
    """Return list of existing safe Adobe cache directories."""
    from glob import glob

    locations: List[Path] = []
    for pattern in SAFE_ADOBE_PATTERNS:
        expanded = Path(pattern).expanduser()
        matches = glob(str(expanded))
        for m in matches:
            p = Path(m)
            if p.exists() and p.is_dir():
                locations.append(p)
    return locations


def build_adobe_trash_plan(excludes: Optional[Iterable[str]] = None) -> List[TrashItem]:
    """Build a concrete list of TrashItem objects for the executor.

    `excludes` is the same gitignore-style glob list as [global_excludes].
    Matching cache folders are left off the plan entirely.
    """
    items: List[TrashItem] = []
    locations = expand_adobe_safe_locations()

    for loc in locations:
        if _matches_exclude(loc, excludes):
            continue
        try:
            size = 0
            # Use du for speed and accuracy on APFS
            import subprocess
            result = subprocess.run(
                ["du", "-sk", str(loc)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0 or result.stdout.strip():
                kb = int(result.stdout.strip().split()[0])
                size = kb * 1024
        except Exception:
            size = 0

        items.append(
            TrashItem(
                path=loc,
                size_bytes=size,
                category="adobe_cache",
                reason="Safe Adobe application cache / temp files",
                original_location=str(loc),
            )
        )

    return items
