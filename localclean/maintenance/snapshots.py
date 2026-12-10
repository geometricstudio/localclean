"""
Local Time Machine snapshots — the one place localclean talks to `tmutil`.

Time Machine keeps APFS snapshots on the internal SSD before each backup.
macOS marks them purgeable, and deleting them never touches the external
backup. The `snapshots` command, SmartScan and the `maintain` task all use
this module, so they can't disagree about what is there.

`run` and `disk_free` can be swapped out, so the logic is testable without
a Mac or a Time Machine disk.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from typing import Callable, List

PREFIX = "com.apple.TimeMachine."
SUFFIX = ".local"


class SnapshotListError(RuntimeError):
    """tmutil couldn't list the snapshots (not the same as 'there are none')."""


@dataclass(frozen=True)
class Snapshot:
    name: str   # com.apple.TimeMachine.2026-06-11-011208.local
    date: str   # 2026-06-11-011208 — what `tmutil deletelocalsnapshots` takes


@dataclass(frozen=True)
class DeleteResult:
    snapshot: Snapshot
    ok: bool
    freed_bytes: int = 0
    error: str = ""


def snapshot_date(name: str) -> str:
    """com.apple.TimeMachine.2026-06-11-011208.local → 2026-06-11-011208"""
    date = name[len(PREFIX):] if name.startswith(PREFIX) else name
    return date[: -len(SUFFIX)] if date.endswith(SUFFIX) else date


def parse_snapshot_list(text: str) -> List[Snapshot]:
    """Snapshot lines from `tmutil listlocalsnapshots /` (the header line is skipped)."""
    return [
        Snapshot(name=line, date=snapshot_date(line))
        for line in (raw.strip() for raw in text.splitlines())
        if line.startswith(PREFIX)
    ]


def list_local_snapshots(run: Callable = subprocess.run) -> List[Snapshot]:
    """Local snapshots on the startup disk. Raises SnapshotListError if tmutil fails."""
    try:
        result = run(
            ["tmutil", "listlocalsnapshots", "/"],
            capture_output=True, text=True, timeout=15,
        )
    except Exception as e:  # tmutil missing, timed out…
        raise SnapshotListError(str(e)) from e
    if result.returncode != 0:
        raise SnapshotListError((result.stderr or result.stdout).strip() or f"tmutil exited {result.returncode}")
    return parse_snapshot_list(result.stdout)


def delete_snapshot(
    snap: Snapshot,
    run: Callable = subprocess.run,
    disk_free: Callable[[], int] = lambda: shutil.disk_usage("/").free,
) -> DeleteResult:
    """Delete one local snapshot. Never raises; the result says what happened.

    Freed space is measured as the change in free space, because APFS can't
    say in advance how much a snapshot holds.
    """
    try:
        before = disk_free()
        result = run(
            ["tmutil", "deletelocalsnapshots", snap.date],
            capture_output=True, text=True, timeout=60,
        )
        freed = max(0, disk_free() - before)
    except Exception as e:
        return DeleteResult(snap, ok=False, error=str(e))
    if result.returncode != 0:
        return DeleteResult(snap, ok=False, freed_bytes=freed,
                            error=(result.stderr or result.stdout).strip())
    return DeleteResult(snap, ok=True, freed_bytes=freed)
