"""
Core scanner implementation.

Goals for v0.1:
- Fast "good enough" size estimates using `du` where possible (very accurate on APFS)
- Graceful handling of permission errors (especially without Full Disk Access)
- Never follow into excluded paths
- Return structured ScanResult objects suitable for rich reporting and later execution
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional

from localclean.categories.definitions import Category, RiskLevel


@dataclass
class ScannedItem:
    path: Path
    size_bytes: int
    category: str
    is_directory: bool = True


@dataclass
class ScanResult:
    category: Category
    total_size_bytes: int = 0
    items: List[ScannedItem] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    skipped_by_exclude: int = 0


def human_size(num_bytes: int) -> str:
    """Simple human readable size (we'll use humanize in UI layer too)."""
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if num_bytes < 1024.0:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} PB"


def expand_path(path_str: str) -> Path:
    return Path(path_str).expanduser().resolve()


def _matches_exclude(path: Path, patterns) -> bool:
    """
    Gitignore-style-ish exclude matching used by every scan_* function.

    Supports a leading "**/" (match this segment anywhere in the path) and a
    trailing "/**" (match this directory itself AND everything under it — a
    plain fnmatch of "**/.venv/**" against the bare ".../repo/.venv" path
    would otherwise miss the directory itself, only matching its contents).
    Falls back to a plain fnmatch against the full path for exact patterns.
    """
    if not patterns:
        return False
    path_str = str(path)
    parts = path.parts
    for raw in patterns:
        pat = (raw or "").strip()
        if not pat:
            continue
        if fnmatch.fnmatch(path_str, pat):
            return True
        core = pat
        if core.startswith("**/"):
            core = core[3:]
        if core.endswith("/**"):
            core = core[:-3]
        if not core:
            continue
        if "/" not in core:
            if any(fnmatch.fnmatch(part, core) for part in parts):
                return True
        else:
            core_parts = Path(core).parts
            n = len(core_parts)
            for i in range(len(parts) - n + 1):
                if all(fnmatch.fnmatch(parts[i + j], core_parts[j]) for j in range(n)):
                    return True
    return False


def run_du_size(path: Path, timeout: int = 30) -> Optional[int]:
    """
    Use macOS `du -sk` for fast, accurate size on APFS (respects clone semantics better than pure Python).
    Returns size in bytes or None on failure.
    """
    if not path.exists():
        return 0
    try:
        result = subprocess.run(
            ["du", "-sk", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = result.stdout.strip()
        if out:
            # du -sk outputs: "12345\t/path"
            # We accept non-zero exit because du often returns 1 when it hits
            # permission errors deeper in the tree but still reports partial size.
            kb = int(out.split()[0])
            return kb * 1024
    except Exception:
        pass
    return None


def walk_old_files(
    root: Path,
    min_age_days: int,
    protected_names: Optional[Iterable[str]] = None,
    excludes: Optional[Iterable[str]] = None,
) -> List[ScannedItem]:
    """
    Files under root whose *file* mtime is older than min_age_days.

    Directory mtime is ignored: log folders are touched whenever a new line
    is written, so using the folder date would skip gigabytes of old logs.
    Protected first-level names are skipped entirely. `excludes` (gitignore-style
    globs such as "**/.git/**", the same ones the user configures under
    [global_excludes] in config.toml) are honored here too.
    """
    import time as _time

    items: List[ScannedItem] = []
    if not root.exists() or min_age_days <= 0:
        return items

    cutoff = _time.time() - (min_age_days * 86400)
    protected = [p.lower() for p in (protected_names or [])]
    excl = list(excludes or [])

    def _protected(name: str) -> bool:
        low = name.lower()
        return any(fnmatch.fnmatch(low, pat) for pat in protected)

    try:
        top = list(root.iterdir())
    except (PermissionError, OSError):
        return items

    for child in top:
        if _protected(child.name) or _matches_exclude(child, excl):
            continue
        if child.is_file() or child.is_symlink():
            try:
                if child.stat().st_mtime <= cutoff:
                    items.append(
                        ScannedItem(
                            path=child,
                            size_bytes=child.stat().st_size,
                            category="user_logs",
                            is_directory=False,
                        )
                    )
            except OSError:
                continue
            continue
        if not child.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(child, followlinks=False):
            # Don't descend into obvious heavy/irrelevant trees, or configured excludes
            dirnames[:] = [
                d for d in dirnames
                if d not in {".git", ".Trash"} and not _matches_exclude(Path(dirpath) / d, excl)
            ]
            for fn in filenames:
                fp = Path(dirpath) / fn
                if _matches_exclude(fp, excl):
                    continue
                try:
                    st = fp.stat()
                except OSError:
                    continue
                if st.st_mtime <= cutoff:
                    items.append(
                        ScannedItem(
                            path=fp,
                            size_bytes=st.st_size,
                            category="user_logs",
                            is_directory=False,
                        )
                    )
    return items


def scan_aged_files(cat: Category, excludes: Optional[Iterable[str]] = None) -> ScanResult:
    """Reclaimable size = old files only, not the live log folder."""
    result = ScanResult(category=cat)
    for raw_path in cat.target_paths:
        p = expand_path(raw_path)
        if not p.exists():
            continue
        found = walk_old_files(p, cat.min_age_days, cat.protected_children, excludes)
        result.items.extend(found)
        result.total_size_bytes += sum(i.size_bytes for i in found)
    return result


def scan_simple_directory(cat: Category, excludes: Iterable[str]) -> ScanResult:
    """
    Basic implementation for categories that are just one or more directories
    where we want the total size of the contents.
    """
    result = ScanResult(category=cat)

    for raw_path in cat.target_paths:
        raw_expanded = Path(raw_path).expanduser()
        p = raw_expanded.resolve()
        if not p.exists():
            continue
        # Check both forms: on macOS /tmp and /var are themselves symlinks to
        # /private/tmp and /private/var, so .resolve() can rewrite a path a
        # user's exclude pattern was written against. Matching only the
        # resolved form silently misses excludes written the natural way.
        if _matches_exclude(raw_expanded, excludes) or _matches_exclude(p, excludes):
            result.skipped_by_exclude += 1
            continue
        try:
            size = run_du_size(p) or 0
            # For "delete_contents_only" we still report the size of the parent
            # because that's what will be reclaimed when we delete inside it.
            item = ScannedItem(
                path=p,
                size_bytes=size,
                category=cat.key,
                is_directory=True,
            )
            result.items.append(item)
            result.total_size_bytes += size
        except PermissionError as e:
            result.errors.append(f"Permission denied: {p} — {e}")
        except Exception as e:
            result.errors.append(f"Error scanning {p}: {e}")

    return result


def scan_category(cat: Category, global_excludes: Optional[List[str]] = None) -> ScanResult:
    """
    Public entry point. Routes to the right scanner based on category type.
    """
    global_excludes = global_excludes or []

    if cat.key == "user_logs":
        return scan_aged_files(cat, global_excludes)

    if cat.key in ("user_caches", "xcode"):
        return scan_simple_directory(cat, global_excludes)

    if cat.key == "trash":
        return scan_trash_locations(cat)

    if cat.key == "ds_store":
        return scan_ds_store(cat, global_excludes)

    if cat.key == "old_downloads":
        return scan_old_downloads(cat, global_excludes)

    if cat.key == "dev_artifacts":
        return scan_dev_artifacts(cat, global_excludes)

    if cat.key == "browser_caches":
        return scan_browser_caches(cat, global_excludes)

    # Fallback
    return ScanResult(category=cat)


def scan_trash_locations(cat: Category) -> ScanResult:
    """Handle user trash + volume trashes."""
    result = ScanResult(category=cat)

    candidates = [
        Path.home() / ".Trash",
    ]

    # External volumes
    volumes = Path("/Volumes")
    if volumes.exists():
        for vol in volumes.iterdir():
            if vol.is_dir():
                # Classic .Trashes and root .Trashes on some volumes
                candidates.append(vol / ".Trashes")
                candidates.append(vol / ".Trash")

    for trash_path in candidates:
        if not trash_path.exists():
            continue
        try:
            size = run_du_size(trash_path) or 0
            result.items.append(
                ScannedItem(path=trash_path, size_bytes=size, category=cat.key)
            )
            result.total_size_bytes += size
        except Exception as e:
            result.errors.append(str(e))

    return result


def scan_browser_caches(cat: Category, excludes: Iterable[str]) -> ScanResult:
    """Common browser cache locations."""
    result = ScanResult(category=cat)
    home = Path.home()

    browser_paths = [
        home / "Library/Caches/com.apple.Safari",
        home / "Library/Caches/Google/Chrome",
        home / "Library/Application Support/Google/Chrome/Default/Application Cache",
        home / "Library/Caches/com.brave.Browser",
        # Add Arc, Firefox etc. if present
    ]

    for p in browser_paths:
        if p.exists() and not _matches_exclude(p, excludes):
            size = run_du_size(p) or 0
            if size > 5 * 1024 * 1024:
                result.items.append(ScannedItem(path=p, size_bytes=size, category=cat.key))
                result.total_size_bytes += size

    return result


# =============================================================================
# New high-value category scanners
# =============================================================================

import time
from glob import glob


def scan_ds_store(cat: Category, excludes: Iterable[str]) -> ScanResult:
    """Recursively find all .DS_Store files under ~ (with reasonable excludes)."""
    result = ScanResult(category=cat)
    home = Path.home()

    # Common places .DS_Store appears
    search_roots = [
        home / "Desktop",
        home / "Documents",
        home / "Downloads",
        home / "Pictures",
        home / "Movies",
        home / "Projects",
        home / "Developer",
    ]

    ds_files: List[Path] = []
    for root in search_roots:
        if not root.exists():
            continue
        for ds in root.rglob(".DS_Store"):
            try:
                # Skip inside common heavy ignored dirs, or user-configured excludes
                if any(x in str(ds) for x in [".git", "node_modules", "__pycache__", ".venv"]):
                    continue
                if _matches_exclude(ds, excludes):
                    continue
                ds_files.append(ds)
            except Exception:
                continue

    for ds in ds_files:
        try:
            size = ds.stat().st_size if ds.exists() else 0
            result.items.append(
                ScannedItem(path=ds, size_bytes=size, category=cat.key, is_directory=False)
            )
            result.total_size_bytes += size
        except Exception as e:
            result.errors.append(str(e))

    return result


def scan_old_downloads(cat: Category, excludes: Iterable[str]) -> ScanResult:
    """Find large or old files in ~/Downloads."""
    result = ScanResult(category=cat)
    downloads = Path.home() / "Downloads"
    if not downloads.exists():
        return result

    # Thresholds (can be made configurable later)
    min_age_days = 60
    min_size_mb = 50
    cutoff = time.time() - (min_age_days * 86400)

    for entry in downloads.iterdir():
        if _matches_exclude(entry, excludes):
            continue
        try:
            if entry.is_dir():
                # For directories, use du size
                size = run_du_size(entry) or 0
            else:
                stat = entry.stat()
                if stat.st_mtime > cutoff and stat.st_size < (min_size_mb * 1024 * 1024):
                    continue
                size = stat.st_size

            if size > (min_size_mb * 1024 * 1024):  # only report if over threshold
                result.items.append(
                    ScannedItem(path=entry, size_bytes=size, category=cat.key, is_directory=entry.is_dir())
                )
                result.total_size_bytes += size
        except Exception:
            continue

    return result


def scan_dev_artifacts(cat: Category, excludes: Iterable[str]) -> ScanResult:
    """Find common developer build artifacts (node_modules, target, .next, etc.)."""
    result = ScanResult(category=cat)

    roots = [
        Path.home() / "Projects",
        Path.home() / "Developer",
        Path.home() / "code",
        Path.home() / "work",
    ]

    artifact_dirs = ["node_modules", "target", ".next", "dist", "build", ".venv", "venv", ".cargo"]

    for root in roots:
        if not root.exists():
            continue
        for artifact in artifact_dirs:
            for match in root.rglob(artifact):
                if match.is_dir() and not _matches_exclude(match, excludes):
                    try:
                        size = run_du_size(match) or 0
                        if size > 10 * 1024 * 1024:  # only interesting if >10MB
                            result.items.append(
                                ScannedItem(path=match, size_bytes=size, category=cat.key)
                            )
                            result.total_size_bytes += size
                    except Exception:
                        continue

    return result
