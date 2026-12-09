"""
Restore items from a previous cleanup — the logic behind `localclean undo`.

Kept free of Rich and Typer so the safety rules can be tested directly:
- Only items still in the Trash are restored.
- Nothing is ever restored over a file or folder that already exists,
  checked when the plan is made AND again just before each move.
- Reports are read, never changed or deleted.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

REPORT_DIR = Path.home() / "localclean" / "reports"
TRASH_DIR = Path.home() / ".Trash"


@dataclass(frozen=True)
class RestoreCandidate:
    original_path: Path
    trash_path: Optional[Path]
    size_human: str
    status: str  # 'found' | 'missing' | 'exists'


# ── Reports ────────────────────────────────────────────────────────────────────

def list_reports(report_dir: Path = REPORT_DIR, limit: int = 20) -> List[Tuple[int, Path, dict]]:
    """Executed reports among the newest `limit` files, as (number, path, data).

    Numbers count every file looked at, so they match the order on disk.
    """
    rows = []
    for i, p in enumerate(sorted(report_dir.glob("*.json"), reverse=True)[:limit], 1):
        try:
            data = json.loads(p.read_text())
            if not data.get("executed", False):
                continue
            data["summary"]["items_moved"], data["summary"]["total_size_human"]
        except Exception:
            continue
        rows.append((i, p, data))
    return rows


def latest_undoable_report(report_dir: Path = REPORT_DIR) -> Optional[Path]:
    """Newest report that was executed and actually moved something."""
    for p in sorted(report_dir.glob("*.json"), reverse=True):
        try:
            data = json.loads(p.read_text())
            if data.get("executed") and data["summary"]["items_moved"] > 0:
                return p
        except Exception:
            continue
    return None


def resolve_report(report: str, report_dir: Path = REPORT_DIR) -> Path:
    """A report given by full path or by file name inside the report folder."""
    path = Path(report)
    if not path.is_absolute():
        path = report_dir / report
    if not path.exists():
        raise FileNotFoundError(path)
    return path


def load_report(path: Path) -> dict:
    return json.loads(path.read_text())


# ── Planning ───────────────────────────────────────────────────────────────────

def find_in_trash(original: Path, trash: Path = TRASH_DIR) -> Optional[Path]:
    """Where `original` sits in the Trash: same name, or a numbered copy like `name (2).ext`."""
    exact = trash / original.name
    if exact.exists():
        return exact
    if not trash.exists():
        return None
    stem, suffix = original.stem, original.suffix
    pattern = rf"{re.escape(stem)}(\s\(\d+\))?$"
    matches = [
        p for p in trash.iterdir()
        if p.stem.startswith(stem) and p.suffix == suffix and re.match(pattern, p.stem)
    ]
    return matches[0] if matches else None


def plan_restore(items: List[dict], trash: Path = TRASH_DIR) -> List[RestoreCandidate]:
    """Decide, for each report item, whether it can be restored. Changes nothing."""
    candidates = []
    for item in items:
        original = Path(item["path"])
        size_human = item.get("size_human", "?")
        if original.exists():
            candidates.append(RestoreCandidate(original, None, size_human, "exists"))
            continue
        found = find_in_trash(original, trash)
        status = "found" if found else "missing"
        candidates.append(RestoreCandidate(original, found, size_human, status))
    return candidates


# ── Restoring ──────────────────────────────────────────────────────────────────

def restore_one(candidate: RestoreCandidate) -> None:
    """Move one item back from the Trash. Raises instead of overwriting anything."""
    if candidate.status != "found" or candidate.trash_path is None:
        raise ValueError(f"not restorable: {candidate.original_path}")
    # Checked again here: something may have been created at the destination
    # while the user was reading the plan. shutil.move would silently replace
    # a file, or move a folder *inside* an existing one.
    if candidate.original_path.exists():
        raise FileExistsError(f"already exists, not overwriting: {candidate.original_path}")
    if not candidate.trash_path.exists():
        raise FileNotFoundError(f"no longer in Trash: {candidate.trash_path}")
    candidate.original_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(candidate.trash_path), str(candidate.original_path))
