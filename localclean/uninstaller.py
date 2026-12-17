"""
App Uninstaller for localclean.

High-value feature: Given an app name or .app path, discover and safely
remove all associated leftovers while being extremely conservative.

Key principles:
- Bundle Identifier is the gold standard for matching (exact & safe)
- App name is used as fallback with user confirmation
- Never deletes the .app itself unless --also-remove-app is passed
- Everything goes through the existing executor + send2trash + reports
- Detailed plan always shown before execution
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Set

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from localclean.core.executor import TrashItem, execute_trash_plan, human_size

console = Console()

_SYSTEM_LIBRARY = Path("/Library")


@dataclass
class AppInfo:
    name: str
    path: Optional[Path] = None          # Path to the .app bundle
    bundle_id: Optional[str] = None
    executable: Optional[str] = None


def find_app_by_name(name: str) -> Optional[Path]:
    """Search common locations for an .app bundle matching the name."""
    search_dirs = [
        Path("/Applications"),
        Path.home() / "Applications",
        Path("/Applications/Utilities"),
        Path("/System/Applications"),
    ]

    name_lower = name.lower().replace(".app", "")

    for base in search_dirs:
        if not base.exists():
            continue
        for app_path in base.glob("*.app"):
            if name_lower in app_path.name.lower():
                return app_path
        # Also search one level deep (some apps are in folders)
        for sub in base.iterdir():
            if sub.is_dir():
                for app_path in sub.glob("*.app"):
                    if name_lower in app_path.name.lower():
                        return app_path

    return None


def get_app_info(identifier: str) -> Optional[AppInfo]:
    """
    identifier can be:
      - App name (e.g. "CleanMyMac")
      - Full path to .app
      - Bundle ID (we'll try to reverse find it, but name/path is better)
    """
    app_path: Optional[Path] = None

    if identifier.endswith(".app") or "/" in identifier:
        app_path = Path(identifier).expanduser().resolve()
        if not app_path.exists() or not app_path.suffix == ".app":
            app_path = None
    else:
        app_path = find_app_by_name(identifier)

    if not app_path or not app_path.exists():
        # Try treating it as a bundle ID and search for any matching folders later
        return AppInfo(name=identifier, bundle_id=identifier)

    # Read Info.plist
    info_plist = app_path / "Contents" / "Info.plist"
    bundle_id = None
    executable = None
    display_name = app_path.stem

    if info_plist.exists():
        try:
            with open(info_plist, "rb") as f:
                data = plistlib.load(f)
            bundle_id = data.get("CFBundleIdentifier")
            executable = data.get("CFBundleExecutable")
            display_name = data.get("CFBundleDisplayName") or data.get("CFBundleName") or display_name
        except Exception:
            pass

    return AppInfo(
        name=display_name,
        path=app_path,
        bundle_id=bundle_id,
        executable=executable,
    )


# Program names many unrelated apps share; they say nothing about whose file it is.
_SHARED_NAMES = {"app", "applet", "application", "electron", "helper", "java", "launcher", "main", "node", "python"}
_FILE_SUFFIXES = (".plist", ".log", ".savedstate", ".binarycookies")


class _Matcher:
    """Decides whether a file or folder belongs to one app.

    Whole names only. The old "*name*" search made uninstalling "Arc" pick up
    "Archive Photos" and any agent whose text contained "search".
    - Bundle ID (com.company.app): anywhere in a name, at a word boundary, so
      com.company.app.helper matches and com.company.apple doesn't.
    - App or program name: the file must have exactly that name. One level
      down it also has to sit in the app's vendor folder (Adobe/Photoshop).
    - App already deleted, so only a name is known: also one part of a
      reversed-domain name, with or without a version (com.macpaw.CleanMyMac5).
    """

    def __init__(self, info: AppInfo):
        bid = (info.bundle_id or "").strip()
        self.app_path = info.path
        self.bundle_id = bid if re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+", bid) else ""
        self.names = {n.strip().lower() for n in (info.name, info.executable) if n and n.strip()} - _SHARED_NAMES
        self._bid = (re.compile(rf"(?<![a-z0-9]){re.escape(self.bundle_id.lower())}(?![a-z0-9])")
                     if self.bundle_id else None)
        self._part = None
        if not self.bundle_id and self.names:
            alts = "|".join(re.escape(n) for n in sorted(self.names))
            self._part = re.compile(rf"\.(?:{alts})\d*(?:\.|$)")
        self._vendor_words = {w for w in re.split(r"[^a-z0-9]+", f"{self.bundle_id} {info.name or ''}".lower())
                              if len(w) >= 4 and w not in _GENERIC_WORDS}

    def has_id(self, text: str) -> bool:
        low = text.lower()
        return bool((self._bid and self._bid.search(low)) or (self._part and self._part.search(low)))

    def _same_name(self, filename: str) -> bool:
        low = filename.lower()
        return low in self.names or any(low.endswith(s) and low[:-len(s)] in self.names for s in _FILE_SUFFIXES)

    def top(self, p: Path) -> bool:
        return self.has_id(p.name) or self._same_name(p.name)

    def nested(self, p: Path) -> bool:
        return self.has_id(p.name) or (self._same_name(p.name) and p.parent.name.lower() in self._vendor_words)

    def agent(self, plist: Path, raw: bytes) -> bool:
        """A launchd plist is the app's when its name or label says so, or it starts the app's own files."""
        if self.has_id(plist.name):
            return True
        try:
            data = plistlib.loads(raw)
        except Exception:
            return False
        if not isinstance(data, dict):
            return False
        owners = data.get("AssociatedBundleIdentifiers") or []
        if self.has_id(str(data.get("Label") or "")) or any(
                self.has_id(str(o)) for o in ([owners] if isinstance(owners, str) else owners)):
            return True
        args = data.get("ProgramArguments") or []
        for arg in [data.get("Program") or ""] + (args if isinstance(args, list) else []):
            low = str(arg).lower()
            if self.app_path and f"{self.app_path}/".lower() in low:
                return True
            if any(f"/{n}.app/" in low or f"/application support/{n}/" in low for n in self.names):
                return True
        return False


def _children(folder: Path) -> List[Path]:
    """What's in a folder; nothing when it's missing or macOS won't let us look."""
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _find_matching_paths(base: Path, match: _Matcher) -> Set[Path]:
    """The app's files and folders in `base`, and one level down for vendor folders."""
    found: Set[Path] = set()
    for child in _children(base):
        if match.top(child):
            found.add(child)  # goes to the Trash whole, so no need to look inside
            continue
        try:
            is_folder = child.is_dir() and not child.is_symlink()
        except OSError:
            continue
        if is_folder:
            found.update(c for c in _children(child) if match.nested(c))
    return found


def find_leftovers(
    app_info: AppInfo,
    excludes: Optional[Iterable[str]] = None,
) -> List[Path]:
    """
    Files and folders that belong to this app, biggest first (rules: _Matcher).
    """
    leftovers: Set[Path] = set()
    home = Path.home()
    match = _Matcher(app_info)

    # === User Library locations (highest confidence) ===
    library_locations = [
        home / "Library" / "Application Support",
        home / "Library" / "Caches",
        home / "Library" / "Preferences",
        home / "Library" / "Logs",
        home / "Library" / "Saved Application State",
        home / "Library" / "Containers",
        home / "Library" / "Group Containers",
        home / "Library" / "WebKit",
        home / "Library" / "Cookies",
        home / "Library" / "Application Scripts",
    ]
    for loc in library_locations:
        leftovers.update(_find_matching_paths(loc, match))

    # === Background items: the user's, then system-wide ones plus the helper
    # program they run. System ones need the admin password (split_admin_items).
    for folder in (home / "Library" / "LaunchAgents", _SYSTEM_LIBRARY / "LaunchAgents",
                   _SYSTEM_LIBRARY / "LaunchDaemons"):
        for plist in _children(folder):
            if plist.suffix != ".plist":
                continue
            try:
                raw = plist.read_bytes()
            except OSError:
                raw = b""
            if not match.agent(plist, raw):
                continue
            leftovers.add(plist)
            try:
                data = plistlib.loads(raw)
                prog = Path(str(data.get("Program") or (data.get("ProgramArguments") or [""])[0]))
            except Exception:
                continue
            if prog.parent == _SYSTEM_LIBRARY / "PrivilegedHelperTools" and prog.exists():
                leftovers.add(prog)

    from localclean.core.scanner import _matches_exclude

    # Filter out obviously dangerous or too broad matches
    filtered: List[Path] = []
    for p in leftovers:
        if _matches_exclude(p, excludes):
            continue
        p_str = str(p).lower()
        # Avoid deleting entire "Adobe" folder if only looking for one app, etc.
        if any(bad in p_str for bad in ["/library/application support/adobe", "/library/caches/adobe"]):
            if app_info.bundle_id and "adobe" not in app_info.bundle_id.lower():
                continue
        filtered.append(p)

    # Sort by size (biggest first) for better UX
    def get_size(p: Path) -> int:
        try:
            if p.is_dir():
                result = subprocess.run(["du", "-sk", str(p)], capture_output=True, text=True, timeout=10)
                if result.stdout.strip():
                    return int(result.stdout.split()[0]) * 1024
            return p.stat().st_size
        except Exception:
            return 0

    filtered.sort(key=get_size, reverse=True)
    return filtered


def build_uninstall_plan(
    app_info: AppInfo,
    include_app: bool = False,
    excludes: Optional[Iterable[str]] = None,
) -> List[TrashItem]:
    """Turn discovered leftovers into TrashItem objects for the executor."""
    leftovers = find_leftovers(app_info, excludes=excludes)
    items: List[TrashItem] = []

    for path in leftovers:
        try:
            if path.is_dir():
                size = 0
                result = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, timeout=15)
                if result.stdout.strip():
                    size = int(result.stdout.split()[0]) * 1024
            else:
                size = path.stat().st_size
        except Exception:
            size = 0

        reason = f"Leftovers from {app_info.name}"
        if app_info.bundle_id and app_info.bundle_id.lower() in str(path).lower():
            reason = f"Bundle ID match for {app_info.bundle_id}"

        items.append(
            TrashItem(
                path=path,
                size_bytes=size,
                category="app_leftover",
                reason=reason,
                original_location=str(path),
            )
        )

    from localclean.core.scanner import _matches_exclude

    # Optionally include the .app itself
    if include_app and app_info.path and app_info.path.exists() and not _matches_exclude(app_info.path, excludes):
        try:
            size = 0
            result = subprocess.run(["du", "-sk", str(app_info.path)], capture_output=True, text=True, timeout=15)
            if result.stdout.strip():
                size = int(result.stdout.split()[0]) * 1024
            items.append(
                TrashItem(
                    path=app_info.path,
                    size_bytes=size,
                    category="app_bundle",
                    reason=f"Main application bundle: {app_info.name}",
                )
            )
        except Exception:
            pass

    return items


def list_installed_apps(max_apps: int = 80) -> list:
    """User-installable apps in /Applications and ~/Applications (not /System)."""
    from concurrent.futures import ThreadPoolExecutor

    roots = [
        Path("/Applications"),
        Path.home() / "Applications",
        Path("/Applications/Utilities"),
    ]
    skip_names = {"Safari.app", "Mail.app", "Photos.app", "Music.app", "TV.app",
                  "Messages.app", "FaceTime.app", "Maps.app", "News.app",
                  "Books.app", "Podcasts.app", "Stocks.app", "VoiceMemos.app"}
    paths: List[Path] = []
    for root in roots:
        if not root.exists():
            continue
        try:
            for p in root.iterdir():
                if p.suffix == ".app":
                    if p.name in skip_names:
                        continue
                    paths.append(p)
                elif p.is_dir() and not p.name.startswith("."):
                    try:
                        paths.extend(p.glob("*.app"))
                    except PermissionError:
                        continue
        except PermissionError:
            continue

    def _one(app_path: Path) -> Optional[dict]:
        info = get_app_info(str(app_path))
        if not info:
            return None
        bundle_id = info.bundle_id or ""
        apple = bundle_id.startswith("com.apple.")
        size = 0
        try:
            r = subprocess.run(
                ["du", "-sk", str(app_path)],
                capture_output=True, text=True, timeout=8,
            )
            if r.stdout.strip():
                size = int(r.stdout.split()[0]) * 1024
        except Exception:
            pass
        last_used = ""
        try:
            r = subprocess.run(
                ["mdls", "-name", "kMDItemLastUsedDate", "-raw", str(app_path)],
                capture_output=True, text=True, timeout=3,
            )
            raw = (r.stdout or "").strip()
            if raw and raw != "(null)":
                last_used = raw[:19]
        except Exception:
            pass
        return {
            "name": info.name,
            "path": str(app_path),
            "bundle_id": bundle_id,
            "size_bytes": size,
            "last_used": last_used,
            "apple": apple,
            "uninstallable": (not apple) and str(app_path).startswith(
                (str(Path("/Applications")), str(Path.home() / "Applications"))
            ),
        }

    rows: list = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for item in pool.map(_one, paths[:max_apps]):
            if item:
                rows.append(item)
    rows.sort(key=lambda r: -r["size_bytes"])
    return rows


def needs_admin(path: Path) -> bool:
    """True when moving this path to Trash needs the admin password."""
    try:
        return not (os.access(path.parent, os.W_OK) and os.access(path, os.W_OK))
    except OSError:
        return True


def split_admin_items(plan: List[TrashItem]):
    """(items the user can trash, items that need the admin password)."""
    user, admin = [], []
    for item in plan:
        (admin if needs_admin(item.path) else user).append(item)
    return user, admin


_GENERIC_WORDS = {
    "app", "apps", "com", "net", "org", "mac", "macos", "the", "for", "desktop",
    "helper", "update", "updater", "agent", "pro", "inc", "and", "client",
}


def _words(text: str) -> Set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) >= 4 and w not in _GENERIC_WORDS}


def find_vendor_uninstaller(
    app_info: AppInfo,
    applications: Path = Path("/Applications"),
    support: Path = Path("/Library/Application Support"),
    library: Path = Path("/Library"),
) -> Optional[Path]:
    """The app's own uninstaller, if it ships one (Citrix, Adobe, Maxon, …).

    Vendor uninstallers also remove system helpers properly, so they beat
    trashing files by hand. Looks next to the app, in /Applications, inside
    the bundle, in /Library/Application Support (two levels), and in vendor
    folders directly under /Library (two levels).
    """
    keys = _words(app_info.name or "") | _words(app_info.bundle_id or "")
    if not keys:
        return None

    def relevant(p: Path) -> bool:
        return bool(keys & (_words(p.stem) | _words(p.parent.name)))

    candidates: List[Path] = []
    if app_info.path:
        candidates += list(app_info.path.parent.glob("*ninstall*.app"))
        candidates += list((app_info.path / "Contents" / "Resources").glob("*ninstall*.app"))
    if applications.exists():
        candidates += list(applications.glob("*ninstall*.app"))
    if support.exists():
        try:
            candidates += list(support.glob("*/*ninstall*.app"))
            candidates += list(support.glob("*/*/*ninstall*.app"))
        except OSError:
            pass
    # Vendor folders directly in /Library, e.g.
    # /Library/Citrix Workspace/Uninstaller/Uninstall Citrix Workspace.app
    if library.exists():
        skip = {"Apple", "Application Support", "Caches", "Logs", "Preferences", "Frameworks",
                "Developer", "Containers", "Group Containers", "Updates", "Receipts"}
        try:
            for vendor in library.iterdir():
                if vendor.name in skip or not vendor.is_dir() or vendor.name.startswith("."):
                    continue
                if not (keys & _words(vendor.name)):
                    continue
                candidates += list(vendor.glob("*ninstall*.app"))
                candidates += list(vendor.glob("*/*ninstall*.app"))
        except OSError:
            pass
    for c in candidates:
        try:
            if c.exists() and (relevant(c) or (app_info.path and c.parent == app_info.path.parent
                                               and c.parent != applications)):
                return c
        except OSError:
            continue
    return None


def uninstall_app(
    identifier: str,
    execute: bool = False,
    also_remove_app: bool = False,
    force: bool = False,
    excludes: Optional[Iterable[str]] = None,
) -> None:
    """
    Main entry point for the uninstaller.
    Shows a detailed plan and (optionally) executes via the safe executor.
    """
    console.print(Panel.fit(f"Uninstalling leftovers for: [bold]{identifier}[/]", border_style="red"))

    app_info = get_app_info(identifier)
    if not app_info:
        console.print("[red]Could not locate the app.[/]")
        return

    console.print(f"App: [cyan]{app_info.name}[/]")
    if app_info.path:
        console.print(f"Bundle: [dim]{app_info.path}[/]")
    if app_info.bundle_id:
        console.print(f"Bundle Identifier: [green]{app_info.bundle_id}[/]")

    plan = build_uninstall_plan(
        app_info, include_app=also_remove_app, excludes=excludes,
    )

    if not plan:
        console.print("[yellow]No obvious leftovers found for this app.[/]")
        if app_info.path:
            console.print(f"[dim]The .app itself is at: {app_info.path}[/]")
        return

    total_size = sum(item.size_bytes for item in plan)
    console.print(f"\n[bold]Found {len(plan)} items[/] (~{human_size(total_size)})")

    # Show nice table
    table = Table(title="Items that will be moved to Trash", show_lines=True)
    table.add_column("Path", style="cyan", overflow="fold")
    table.add_column("Size", justify="right", style="yellow")
    table.add_column("Reason", style="dim")

    for item in plan:  # all of it: you can't agree to what you can't see
        table.add_row(str(item.path), human_size(item.size_bytes), item.reason)

    console.print(table)
    console.print(f"\n[bold red]Total to trash:[/] {human_size(total_size)}")

    if not execute:
        console.print("\n[yellow]This was a dry run.[/]")
        console.print("Run with [bold]--execute[/] when you are ready (everything goes to Trash).")
        if app_info.path:
            console.print(f"[dim]Note: The .app itself was [bold]not[/] included. Use --also-remove-app if desired.[/]")
        return

    # Real execution
    if not force:
        from rich.prompt import Confirm
        if not Confirm.ask("\nProceed with moving these items to the Trash?", default=False):
            console.print("[yellow]Aborted.[/]")
            return

    user_items, admin_items = split_admin_items(plan)
    errors: List[str] = []
    result = None
    task = f"uninstall_{app_info.name.lower().replace(' ', '_')}"
    if user_items:
        result = execute_trash_plan(
            items=user_items,
            dry_run=False,
            task_name=task,
            force=True,  # We already confirmed above
        )
        errors += result.errors or []
    if admin_items:
        from localclean.protect import _admin_trash
        console.print(f"\n[yellow]{len(admin_items)} system item(s) need your Mac password.[/]")
        ok, msg = _admin_trash(admin_items, task_name=task, result=result)
        if not ok:
            errors.append(msg)

    # Counted on disk, not from what each step claimed.
    still = [i.path for i in plan if os.path.lexists(i.path)]
    moved = len(plan) - len(still)
    console.print(f"\n[{'yellow' if still else 'green'}]Moved {moved} of {len(plan)} item(s) to Trash.[/]")
    for p in still:
        console.print(f"[yellow]  Still there: {escape(str(p))}[/]")
    for e in errors:
        console.print(f"[red]  ✗ {e}[/]")
    vendor = find_vendor_uninstaller(app_info)
    if errors and vendor:
        console.print(f"[yellow]This app has its own uninstaller, which removes system parts properly:[/] {vendor}")
    if result and result.report_path:
        console.print(f"[dim]Report saved to {result.report_path}[/]")
