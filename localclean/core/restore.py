"""
Restore items from a previous cleanup — the logic behind `localclean undo`.

Kept free of Rich and Typer so the safety rules can be tested directly:
- Only items still in the Trash are restored.
- Nothing is ever restored over a file or folder that already exists,
  checked when the plan is made AND again just before each move.
- Two items never claim the same Trash item; when it's unclear which
  Trash item is which, the item is skipped ("ambiguous"), never guessed.
- Reports are read, never changed or deleted.
"""

from __future__ import annotations

import json
import re
import shutil
from collections import Counter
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
    status: str  # 'found' | 'missing' | 'exists' | 'ambiguous'


# ── Reports ────────────────────────────────────────────────────────────────────

def list_reports(report_dir: Path = REPORT_DIR, limit: int = 20) -> List[Tuple[int, Path, dict]]:
    """Executed reports among the newest `limit` files, numbered 1, 2, 3… as (number, path, data)."""
    rows = []
    for p in sorted(report_dir.glob("*.json"), reverse=True)[:limit]:
        try:
            data = json.loads(p.read_text())
            if not data.get("executed", False):
                continue
            data["summary"]["items_moved"], data["summary"]["total_size_human"]
        except Exception:
            continue
        rows.append((len(rows) + 1, p, data))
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

def trash_matches(original: Path, trash: Path = TRASH_DIR) -> List[Path]:
    """Everything in the Trash that could be `original`: same name, or a numbered copy like `name (2).ext`."""
    if not trash.exists():
        return []
    stem, suffix = original.stem, original.suffix
    pattern = rf"{re.escape(stem)}(\s\(\d+\))?$"
    return sorted(
        p for p in trash.iterdir()
        if p.stem.startswith(stem) and p.suffix == suffix and re.match(pattern, p.stem)
    )


def _recorded(item: dict, trash: Path) -> Optional[Path]:
    """The Trash location saved at cleanup time, trusted only if it is directly in the Trash."""
    raw = item.get("trash_path")
    if not raw:
        return None
    p = Path(raw)
    return p if p.parent == trash else None


def plan_restore(items: List[dict], trash: Path = TRASH_DIR) -> List[RestoreCandidate]:
    """Decide, for each report item, whether it can be restored. Changes nothing.

    Statuses:
      found      — exactly one Trash item is certainly this one
      exists     — something is already at the original location (never overwritten)
      missing    — no longer in the Trash
      ambiguous  — can't tell which Trash item is which, so it is skipped, not guessed

    Newer reports record where each item landed in the Trash, which settles
    it. Older reports only have names, so an item is restored only when its
    name points at one Trash item that nothing else in the report could own.
    """
    # Locations recorded for other items are never up for grabs by name.
    claimed = {p for p in (_recorded(i, trash) for i in items) if p}
    # Names shared by several items without a recorded location can't be told apart.
    unrecorded_names = Counter(
        Path(i["path"]).name for i in items if not _recorded(i, trash)
    )

    candidates = []
    for item in items:
        original = Path(item["path"])
        size_human = item.get("size_human", "?")

        def add(status, trash_path=None):
            candidates.append(RestoreCandidate(original, trash_path, size_human, status))

        if original.exists():
            add("exists")
            continue

        recorded = _recorded(item, trash)
        if recorded:
            if recorded.exists():
                add("found", recorded)
            else:
                add("missing")
            continue

        if unrecorded_names[original.name] > 1:
            add("ambiguous")
            continue
        matches = [m for m in trash_matches(original, trash) if m not in claimed]
        if len(matches) == 1:
            claimed.add(matches[0])
            add("found", matches[0])
        elif matches:
            add("ambiguous")
        else:
            add("missing")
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
