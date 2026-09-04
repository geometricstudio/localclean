"""
Privacy sweep — local, no telemetry.

SAFE group: recents, saved app state, Quick Look thumbs, clipboard.
BROWSER group: cookies/history (logs you out of sites). Opt-in.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from glob import glob
from pathlib import Path
from typing import List, Optional

from localclean.core.executor import TrashItem
from localclean.core.scanner import run_du_size


@dataclass
class PrivacyTarget:
    key: str
    label: str
    group: str  # "safe" | "browser"
    paths: List[Path]
    size_bytes: int
    note: str
    special: str = ""  # clipboard | none


def _expand(pattern: str) -> List[Path]:
    out: List[Path] = []
    for m in glob(str(Path(pattern).expanduser())):
        p = Path(m)
        if p.exists():
            out.append(p)
    return out


def _size(paths: List[Path]) -> int:
    total = 0
    for p in paths:
        if p.is_file() or p.is_symlink():
            try:
                total += p.stat().st_size
            except OSError:
                pass
        else:
            total += run_du_size(p, timeout=12) or 0
    return total


def _target(key: str, label: str, group: str, patterns: List[str], note: str) -> Optional[PrivacyTarget]:
    paths: List[Path] = []
    for pat in patterns:
        paths.extend(_expand(pat))
    # unique
    uniq: List[Path] = []
    seen = set()
    for p in paths:
        s = str(p)
        if s not in seen:
            seen.add(s)
            uniq.append(p)
    size = _size(uniq)
    if not uniq and size == 0:
        return None
    return PrivacyTarget(key=key, label=label, group=group, paths=uniq, size_bytes=size, note=note)


def collect_privacy_targets(include_browsers: bool = True) -> List[PrivacyTarget]:
    home = Path.home()
    items: List[Optional[PrivacyTarget]] = [
        _target(
            "saved_state",
            "Saved Application State",
            "safe",
            ["~/Library/Saved Application State"],
            "Window restore data. Apps reopen cleanly without it.",
        ),
        _target(
            "recent_items",
            "Recent Items lists",
            "safe",
            [
                "~/Library/Application Support/com.apple.sharedfilelist/com.apple.LSSharedFileList.RecentDocuments.sfl*",
                "~/Library/Application Support/com.apple.sharedfilelist/com.apple.LSSharedFileList.RecentApplications.sfl*",
                "~/Library/Application Support/com.apple.sharedfilelist/com.apple.LSSharedFileList.RecentHosts.sfl*",
            ],
            "Apple menu / Open Recent lists. Not your actual documents.",
        ),
        _target(
            "quicklook",
            "Quick Look thumbnails",
            "safe",
            [
                "~/Library/Caches/com.apple.QuickLook.thumbnailcache",
                "~/Library/Caches/CloudKit/com.apple.QuickLook.thumbnailcache",
            ],
            "Finder preview cache. Rebuilds as you browse.",
        ),
        PrivacyTarget(
            key="clipboard",
            label="Clipboard",
            group="safe",
            paths=[],
            size_bytes=0,
            note="Clears the current pasteboard only. Does not touch clipboard history apps.",
            special="clipboard",
        ),
    ]

    if include_browsers:
        items.extend([
            _target(
                "safari",
                "Safari cookies & history",
                "browser",
                [
                    "~/Library/Cookies/Cookies.binarycookies",
                    "~/Library/Safari/History.db",
                    "~/Library/Safari/History.db-wal",
                    "~/Library/Safari/History.db-shm",
                    "~/Library/Safari/Downloads.plist",
                    "~/Library/Safari/RecentlyClosedTabs.plist",
                    "~/Library/Safari/TopSites.plist",
                    "~/Library/Safari/LocalStorage",
                ],
                "Logs you out of Safari sites. Needs Full Disk Access for a complete clear.",
            ),
            _target(
                "chrome",
                "Chrome cookies & history",
                "browser",
                [
                    "~/Library/Application Support/Google/Chrome/Default/Cookies",
                    "~/Library/Application Support/Google/Chrome/Default/History",
                    "~/Library/Application Support/Google/Chrome/Default/Visited Links",
                    "~/Library/Application Support/Google/Chrome/Default/Network Action Predictor",
                ],
                "Logs you out of Chrome. Close Chrome first.",
            ),
            _target(
                "brave",
                "Brave cookies & history",
                "browser",
                [
                    "~/Library/Application Support/BraveSoftware/Brave-Browser/Default/Cookies",
                    "~/Library/Application Support/BraveSoftware/Brave-Browser/Default/History",
                ],
                "Logs you out of Brave. Close Brave first.",
            ),
            _target(
                "arc",
                "Arc cookies & history",
                "browser",
                [
                    "~/Library/Application Support/Arc/User Data/Default/Cookies",
                    "~/Library/Application Support/Arc/User Data/Default/History",
                ],
                "Logs you out of Arc.",
            ),
            _target(
                "edge",
                "Edge cookies & history",
                "browser",
                [
                    "~/Library/Application Support/Microsoft Edge/Default/Cookies",
                    "~/Library/Application Support/Microsoft Edge/Default/History",
                ],
                "Logs you out of Edge.",
            ),
            _target(
                "firefox",
                "Firefox cookies & history",
                "browser",
                [
                    str(home / "Library/Application Support/Firefox/Profiles/*/cookies.sqlite"),
                    str(home / "Library/Application Support/Firefox/Profiles/*/places.sqlite"),
                ],
                "Logs you out of Firefox. Close Firefox first.",
            ),
        ])

    return [t for t in items if t and (t.paths or t.special)]


def build_privacy_plan(
    keys: Optional[List[str]] = None,
    include_browsers: bool = False,
    excludes: Optional[List[str]] = None,
) -> List[TrashItem]:
    from localclean.core.scanner import _matches_exclude

    targets = collect_privacy_targets(include_browsers=True)
    if keys:
        want = set(keys)
        targets = [t for t in targets if t.key in want]
    else:
        targets = [t for t in targets if t.group == "safe" or include_browsers]

    items: List[TrashItem] = []
    for t in targets:
        if t.special:
            continue
        for p in t.paths:
            if _matches_exclude(p, excludes):
                continue
            items.append(TrashItem(
                path=p,
                size_bytes=run_du_size(p, timeout=8) or (p.stat().st_size if p.is_file() else 0),
                category=f"privacy_{t.key}",
                reason=t.label,
            ))
    return items


def clear_clipboard() -> str:
    try:
        subprocess.run(["pbcopy"], input=b"", timeout=3, check=False)
        return "Clipboard cleared."
    except Exception as e:
        return f"Could not clear clipboard: {e}"
