"""
Privacy sweep — local, no telemetry.

SAFE group: Saved Application State (contents only), Recent Items lists,
clipboard. BROWSER group: cookies/history (signs you out of sites). Opt-in.

Rules learned the hard way (2026-12-11 review):
- Saved Application State is emptied, never moved: moving the folder itself
  took it away for three months (macOS doesn't recreate it).
- A browser that is open is skipped: its history and cookie files are live
  databases, and moving them while it runs signs you out of nothing.
- A folder macOS won't let this process read is reported as blocked
  (usually missing Full Disk Access), not silently left out.
- Quick Look's thumbnail cache is gone on macOS 27, so there's no row for it.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from glob import glob
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Set

from localclean.core.executor import TrashItem
from localclean.core.scanner import run_du_size

BLOCKED_NOTE = ("macOS hides this from the dashboard. Use 'Check in Terminal (dry run)' "
                "to see it; run `localclean privacy --execute` there to clear it.")

# Browser key → exact process name (pgrep -x).
BROWSER_PROCESSES = {
    "safari": "Safari",
    "chrome": "Google Chrome",
    "brave": "Brave Browser",
    "arc": "Arc",
    "edge": "Microsoft Edge",
    "firefox": "firefox",
}


@dataclass
class PrivacyTarget:
    key: str
    label: str
    group: str  # "safe" | "browser"
    paths: List[Path]
    size_bytes: int
    note: str
    special: str = ""            # clipboard | ""
    contents_only: bool = False  # trash what's inside each path, never the path itself
    blocked: bool = False        # macOS refused to let this process look
    running: bool = False        # browser is open: skipped until it's closed


def _expand(pattern: str) -> List[Path]:
    return [Path(m) for m in glob(str(Path(pattern).expanduser())) if Path(m).exists()]


def _is_blocked(pattern: str) -> bool:
    """True when the folder that should hold `pattern` exists but can't be read (TCC)."""
    p = Path(pattern).expanduser()
    folder = p if "*" not in p.name and p.is_dir() else p.parent
    while "*" in str(folder):
        folder = folder.parent
    try:
        os.listdir(folder)
        return False
    except PermissionError:
        return True
    except OSError:
        return False  # missing: nothing to clear, not blocked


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


def _target(key: str, label: str, group: str, patterns: List[str], note: str,
            contents_only: bool = False) -> Optional[PrivacyTarget]:
    uniq: List[Path] = []
    for pat in patterns:
        for p in _expand(pat):
            if p not in uniq:
                uniq.append(p)
    if not uniq:
        if any(_is_blocked(pat) for pat in patterns):
            return PrivacyTarget(key=key, label=label, group=group, paths=[], size_bytes=0,
                                 note=BLOCKED_NOTE, blocked=True)
        return None
    return PrivacyTarget(key=key, label=label, group=group, paths=uniq, size_bytes=_size(uniq),
                         note=note, contents_only=contents_only)


def running_browsers(run: Callable = subprocess.run) -> Set[str]:
    """Keys of the browsers that are open right now."""
    out: Set[str] = set()
    for key, proc in BROWSER_PROCESSES.items():
        try:
            r = run(["/usr/bin/pgrep", "-x", proc], capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                out.add(key)
        except Exception:
            pass
    return out


def _chromium(key: str, label: str, profile_dir: str, note: str) -> Optional[PrivacyTarget]:
    # Cookies moved to Default/Network/Cookies in newer Chromium; keep both.
    return _target(key, label, "browser", [
        f"{profile_dir}/Default/Cookies",
        f"{profile_dir}/Default/Network/Cookies",
        f"{profile_dir}/Default/History",
    ], note)


def collect_privacy_targets(include_browsers: bool = True,
                            running: Optional[Iterable[str]] = None) -> List[PrivacyTarget]:
    """What the sweep would clear. `running` = open browser keys (None: ask pgrep)."""
    items: List[Optional[PrivacyTarget]] = [
        _target(
            "saved_state",
            "Saved Application State",
            "safe",
            ["~/Library/Saved Application State"],
            "Window restore data. Emptied, never removed; apps reopen cleanly without it.",
            contents_only=True,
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
                    "~/Library/Containers/com.apple.Safari/Data/Library/Cookies/Cookies.binarycookies",
                    "~/Library/Cookies/Cookies.binarycookies",  # older macOS
                    "~/Library/Safari/History.db",
                    "~/Library/Safari/History.db-wal",
                    "~/Library/Safari/History.db-shm",
                    "~/Library/Safari/Downloads.plist",
                    "~/Library/Safari/RecentlyClosedTabs.plist",
                    "~/Library/Safari/TopSites.plist",
                    "~/Library/Safari/LocalStorage",
                ],
                "Signs you out of Safari sites.",
            ),
            _chromium("chrome", "Chrome cookies & history",
                      "~/Library/Application Support/Google/Chrome", "Signs you out of Chrome."),
            _chromium("brave", "Brave cookies & history",
                      "~/Library/Application Support/BraveSoftware/Brave-Browser", "Signs you out of Brave."),
            _chromium("arc", "Arc cookies & history",
                      "~/Library/Application Support/Arc/User Data", "Signs you out of Arc."),
            _chromium("edge", "Edge cookies & history",
                      "~/Library/Application Support/Microsoft Edge", "Signs you out of Edge."),
            _target(
                "firefox",
                "Firefox cookies & history",
                "browser",
                [
                    "~/Library/Application Support/Firefox/Profiles/*/cookies.sqlite",
                    "~/Library/Application Support/Firefox/Profiles/*/places.sqlite",
                ],
                "Signs you out of Firefox.",
            ),
        ])

    targets = [t for t in items if t and (t.paths or t.special or t.blocked)]
    if include_browsers and any(t.group == "browser" and t.paths for t in targets):
        open_now = set(running_browsers() if running is None else running)
        for t in targets:
            if t.key in open_now:
                t.running = True
                t.note = f"Open — close {BROWSER_PROCESSES[t.key]} first; skipped while it runs."
    return targets


def build_privacy_plan(
    keys: Optional[List[str]] = None,
    include_browsers: bool = False,
    excludes: Optional[List[str]] = None,
    running: Optional[Iterable[str]] = None,
) -> List[TrashItem]:
    """Items to move to the Trash. Open browsers and blocked targets are left out."""
    from localclean.core.scanner import _matches_exclude

    targets = collect_privacy_targets(include_browsers=include_browsers or bool(keys), running=running)
    if keys:
        want = set(keys)
        targets = [t for t in targets if t.key in want]
    else:
        targets = [t for t in targets if t.group == "safe" or include_browsers]

    items: List[TrashItem] = []
    for t in targets:
        if t.special or t.running or t.blocked:
            continue
        paths = t.paths
        if t.contents_only:
            paths = [c for p in t.paths if p.is_dir() for c in sorted(p.iterdir())]
        for p in paths:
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
