"""
Large & Old Files — CleanMyMac-style space hunter.

Scans user folders for big or stale files. External volumes (e.g. BookStudio)
are opt-in so a 3 TB USB library is never walked by accident.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Set

SKIP_DIR_NAMES = {
    ".git", "node_modules", "__pycache__", ".venv", "venv",
    ".Trash", "Library", "Applications", ".lmstudio",
    ".npm", ".cache", ".cargo", ".rustup",
}
SKIP_SUFFIXES = {
    ".photoslibrary", ".photolibrary", ".app", ".framework",
    ".lproj", ".sparsebundle",
}


@dataclass
class LargeFileHit:
    path: Path
    size_bytes: int
    age_days: int
    is_directory: bool = False


@dataclass
class LargeFilesResult:
    hits: List[LargeFileHit] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    scanned_roots: List[Path] = field(default_factory=list)
    skipped_roots: List[str] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(h.size_bytes for h in self.hits)


def _human(n: int) -> str:
    x = float(n)
    for u in ["B", "KB", "MB", "GB", "TB"]:
        if x < 1024:
            return f"{x:.1f} {u}"
        x /= 1024
    return f"{x:.1f} PB"


def default_roots() -> List[Path]:
    home = Path.home()
    candidates = [
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
        home / "Movies",
        home / "Pictures",
        home / "Music",
    ]
    return [p for p in candidates if p.exists()]


def volume_roots() -> List[Path]:
    volumes = Path("/Volumes")
    if not volumes.exists():
        return []
    skip = {"Macintosh HD", "Macintosh HD - Data", "com.apple.TimeMachine.localsnapshots"}
    out = []
    try:
        for p in volumes.iterdir():
            if not p.is_dir():
                continue
            if p.name in skip or p.name.startswith("."):
                continue
            # Data volume sometimes appears as a volume
            if p.name.lower() in {"data", "preboot", "vm", "update"}:
                continue
            out.append(p)
    except PermissionError:
        pass
    return out


def _should_skip_dir(path: Path) -> bool:
    name = path.name
    if name in SKIP_DIR_NAMES or name.startswith("."):
        return True
    lower = name.lower()
    for suf in SKIP_SUFFIXES:
        if lower.endswith(suf):
            return True
    return False


def scan_large_files(
    roots: Optional[Iterable[Path]] = None,
    min_size_mb: int = 100,
    min_age_days: int = 0,
    include_volumes: bool = False,
    max_hits: int = 80,
    excludes: Optional[Iterable[str]] = None,
) -> LargeFilesResult:
    from localclean.core.scanner import _matches_exclude

    result = LargeFilesResult()
    min_bytes = min_size_mb * 1024 * 1024
    cutoff = time.time() - (min_age_days * 86400) if min_age_days else 0

    scan_roots: List[Path] = list(roots) if roots is not None else default_roots()
    if include_volumes:
        scan_roots.extend(volume_roots())
    else:
        for v in volume_roots():
            result.skipped_roots.append(str(v))

    result.scanned_roots = scan_roots
    hits: List[LargeFileHit] = []
    seen: Set[str] = set()

    for root in scan_roots:
        if not root.exists():
            continue
        try:
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                pdir = Path(dirpath)
                # prune
                dirnames[:] = [
                    d for d in dirnames
                    if not _should_skip_dir(pdir / d)
                ]
                for fname in filenames:
                    fp = pdir / fname
                    if _matches_exclude(fp, excludes) or _matches_exclude(pdir, excludes):
                        continue
                    try:
                        st = fp.stat()
                    except (OSError, PermissionError):
                        continue
                    if st.st_size < min_bytes:
                        continue
                    if cutoff and st.st_mtime > cutoff:
                        continue
                    key = str(fp)
                    if key in seen:
                        continue
                    seen.add(key)
                    age = max(0, int((time.time() - st.st_mtime) / 86400))
                    hits.append(
                        LargeFileHit(
                            path=fp,
                            size_bytes=st.st_size,
                            age_days=age,
                            is_directory=False,
                        )
                    )
        except PermissionError as e:
            result.errors.append(f"{root}: {e}")

    hits.sort(key=lambda h: h.size_bytes, reverse=True)
    result.hits = hits[:max_hits]
    return result


def format_hits(result: LargeFilesResult) -> str:
    if not result.hits:
        return "No large/old files above the threshold."
    lines = [f"{len(result.hits)} items · {_human(result.total_bytes)}"]
    for h in result.hits[:40]:
        kind = "dir" if h.is_directory else "file"
        lines.append(
            f"  {_human(h.size_bytes):>10}  {h.age_days:>4}d  {kind:4}  {h.path}"
        )
    return "\n".join(lines)
