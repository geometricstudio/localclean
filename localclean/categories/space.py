"""
Space map + high-value hidden folders (Mail downloads, iOS backups).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from localclean.core.executor import TrashItem
from localclean.core.scanner import run_du_size


@dataclass
class SpaceFolder:
    label: str
    path: Path
    size_bytes: int
    note: str = ""
    trashable: bool = False
    key: str = ""


def _folder(label: str, path: Path, note: str = "", trashable: bool = False, key: str = "") -> Optional[SpaceFolder]:
    if not path.exists():
        return None
    size = run_du_size(path, timeout=20) or 0
    if size <= 0:
        return None
    return SpaceFolder(label=label, path=path, size_bytes=size, note=note, trashable=trashable, key=key)


def home_space_map() -> List[SpaceFolder]:
    home = Path.home()
    names = [
        "Downloads", "Desktop", "Documents", "Pictures", "Movies", "Music",
        "Library", "Applications", "Projects", "Developer",
    ]
    out: List[SpaceFolder] = []
    for name in names:
        f = _folder(name, home / name)
        if f:
            out.append(f)
    lib = home / "Library"
    extras = [
        ("Application Support", lib / "Application Support", "App data — do not wipe wholesale"),
        ("Caches", lib / "Caches", "Safe via localclean clean --category user_caches"),
        ("Containers", lib / "Containers", "Sandboxed app data"),
        ("Group Containers", lib / "Group Containers", "Shared app data"),
        ("Mail", lib / "Mail", "Mailboxes — never auto-delete"),
        ("MobileSync backups", lib / "Application Support" / "MobileSync" / "Backup",
         "iPhone/iPad backups. Review in Finder or iTunes/Finder."),
    ]
    for label, path, note in extras:
        f = _folder(label, path, note=note)
        if f:
            out.append(f)
    out.sort(key=lambda x: -x.size_bytes)
    return out


def hidden_space_targets() -> List[SpaceFolder]:
    home = Path.home()
    items = [
        _folder(
            "iPhone / iPad backups",
            home / "Library" / "Application Support" / "MobileSync" / "Backup",
            note="Device backups. Delete old devices in Finder, or trash here after review.",
            trashable=True,
            key="ios_backups",
        ),
        _folder(
            "Mail downloads",
            home / "Library" / "Containers" / "com.apple.mail" / "Data" / "Library" / "Mail Downloads",
            note="Attachments Mail saved separately. Originals stay in mailboxes.",
            trashable=True,
            key="mail_downloads",
        ),
        _folder(
            "Mail downloads (classic)",
            home / "Library" / "Mail Downloads",
            note="Older Mail attachment folder.",
            trashable=True,
            key="mail_downloads",
        ),
        _folder(
            "iOS software updates",
            home / "Library" / "iTunes" / "iPhone Software Updates",
            note="Old IPSW files. Safe if devices are already updated.",
            trashable=True,
            key="ios_updates",
        ),
    ]
    return [x for x in items if x]


def build_space_trash_plan(keys: Optional[List[str]] = None) -> List[TrashItem]:
    want = set(keys) if keys else {"mail_downloads", "ios_updates"}
    items: List[TrashItem] = []
    for f in hidden_space_targets():
        if not f.trashable or f.key not in want:
            continue
        items.append(TrashItem(
            path=f.path,
            size_bytes=f.size_bytes,
            category=f.key,
            reason=f.label,
        ))
    return items
