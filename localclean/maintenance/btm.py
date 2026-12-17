"""
Background Task Management (sfltool dumpbtm), macOS 26+.

`sfltool dump-login-items` was removed in macOS 26. Background Items,
login items, and SMAppService helpers now live in dumpbtm.
We list them. We never auto-disable SMAppService items (System Settings).

dumpbtm output is split into "Records for UID N" sections: -2 and 0 are
system-wide, the logged-in user has their own UID. The same app record can
appear in several sections, so items are de-duplicated before counting.

Disposition flags, e.g. "[enabled, disallowed, notified]":
  enabled / disabled   whether the item is registered to run
  allowed / disallowed the user's switch in System Settings; "disallowed"
                       means it is switched off and blocked from running,
                       even though it still shows as enabled.
"""

from __future__ import annotations

import os
import pwd
import re
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from localclean.core.paths import is_gone

SYSTEM_UIDS = ("-2", "0")

_UID_HEADER = re.compile(r"^\s*Records for UID (-?\d+)\s*:.*$", re.M)
_UPDATER = re.compile(r"update|sparkle", re.I)


@dataclass
class BtmItem:
    name: str
    item_type: str
    disposition: str
    identifier: str = ""
    developer: str = ""
    url: str = ""
    executable: str = ""
    enabled: bool = False
    allowed: bool = True
    uid: str = ""
    parent: str = ""
    last_use: str = ""

    @property
    def active(self) -> bool:
        """Registered and not switched off by the user."""
        return self.enabled and self.allowed

    @property
    def blocked(self) -> bool:
        """Switched off in System Settings, but still installed."""
        return self.enabled and not self.allowed

    @property
    def is_updater(self) -> bool:
        return bool(_UPDATER.search(f"{self.name} {self.identifier} {self.url}"))

    @property
    def app_group(self) -> str:
        """The app this helper belongs to, as System Settings groups it."""
        return self.parent or self.developer or self.name

    @property
    def key(self) -> str:
        return self.identifier or self.url or self.name


@dataclass
class BtmReport:
    items: List[BtmItem] = field(default_factory=list)
    error: str = ""
    raw_available: bool = False
    current_uid: str = field(default_factory=lambda: str(os.getuid()))

    @property
    def relevant(self) -> List[BtmItem]:
        """Items for this user plus system-wide ones, one record per item.

        Records for other users are dropped. When the same item appears in
        several sections, the current user's record wins.
        """
        mine = [i for i in self.items if i.uid in (self.current_uid, "")]
        system = [i for i in self.items if i.uid in SYSTEM_UIDS]
        seen: Dict[str, BtmItem] = {}
        for i in mine + system:
            seen.setdefault(i.key, i)
        return list(seen.values())

    @property
    def enabled(self) -> List[BtmItem]:
        """Items that can actually run (enabled and not switched off)."""
        return [i for i in self.relevant if i.active]

    @property
    def blocked(self) -> List[BtmItem]:
        return [i for i in self.relevant if i.blocked]

    @property
    def blocked_updaters(self) -> List[BtmItem]:
        """Switched-off updaters: the app will not patch itself."""
        return [i for i in self.blocked if i.is_updater]

    def group_name(self, item: BtmItem) -> str:
        """Readable app name for a helper.

        "Parent Identifier" is often the app record's identifier
        (e.g. "2.us.zoom.xos"); map it back to that record's name.
        """
        if item.parent:
            for i in self.items:
                if i.identifier == item.parent:
                    return i.name
        return item.app_group

    def groups(self) -> Dict[str, List[BtmItem]]:
        """Helpers grouped by app (several plists often share one name)."""
        out: Dict[str, List[BtmItem]] = {}
        for i in self.relevant:
            if i.enabled:
                out.setdefault(self.group_name(i), []).append(i)
        return out

    def orphans(self, exists: Optional[Callable[[str], bool]] = None) -> List[BtmItem]:
        """Stale entries: the plist or app is already gone, but macOS still lists it.

        Nothing to delete; harmless. macOS drops them when its Background
        Items database is reset. A file we aren't allowed to see isn't listed.
        """
        gone = (lambda p: not exists(p)) if exists else is_gone
        out = []
        for i in self.relevant:
            if i.url.startswith("/") and gone(real_path(i.url)):
                out.append(i)
        return out

    def dead_helpers(self, exists: Optional[Callable[[str], bool]] = None) -> List[BtmItem]:
        """Helpers left behind by a removed app: the plist is still there, but
        the program it starts no longer exists. Safe to remove.

        Only when the program is certainly gone. If its folder can't be read,
        the helper may be working, so it is left out."""
        gone = (lambda p: not exists(p)) if exists else is_gone
        exists = exists or os.path.exists
        out = []
        for i in self.relevant:
            url, exe = real_path(i.url), real_path(i.executable)
            if (url.endswith(".plist") and exists(url)
                    and exe.startswith("/") and gone(exe)):
                out.append(i)
        return out

    @property
    def leftover_hints(self) -> List[BtmItem]:
        """Items that are usually safe to review for removal.

        Updaters are never listed here: they keep apps patched. ("armdc" was
        dropped for that reason: ARMDC is Acrobat's update service.)
        """
        patterns = (
            "cleanmymac", "macpaw", "uninstaller", "agsservice",
            "agcinvoker", "adobe.gc",
        )
        out = []
        for i in self.enabled:
            if i.is_updater and not re.search(r"cleanmymac|macpaw", i.identifier, re.I):
                continue
            blob = f"{i.name} {i.identifier} {i.developer}".lower()
            if any(p in blob for p in patterns):
                out.append(i)
        return out


_UID_HOME = re.compile(r"^/Users/(\d+)(/|$)")


def real_path(path: str) -> str:
    """dumpbtm writes home folders as /Users/<uid>/…; map that to the real home."""
    m = _UID_HOME.match(path or "")
    if not m:
        return path
    try:
        home = pwd.getpwuid(int(m.group(1))).pw_dir
    except (KeyError, ValueError):
        return path
    return home + path[m.end(1):]


def _field(chunk: str, key: str) -> str:
    m = re.search(rf"^\s*{re.escape(key)}:\s*(.*)$", chunk, re.M)
    if not m:
        return ""
    val = m.group(1).strip()
    if val in ("(null)", "null"):
        return ""
    return val


def _flags(disposition: str) -> List[str]:
    m = re.search(r"\[([^\]]*)\]", disposition)
    inner = m.group(1) if m else disposition
    return [t.strip().lower() for t in inner.split(",") if t.strip()]


def _parse_section(text: str, uid: str) -> List[BtmItem]:
    chunks = re.split(r"\n\s*#\d+:", text)
    items: List[BtmItem] = []
    for chunk in chunks[1:]:
        name = _field(chunk, "Name")
        if not name:
            continue
        item_type = _field(chunk, "Type")
        # Parent "developer" records are containers, not running helpers
        if item_type.startswith("developer"):
            continue
        disp = _field(chunk, "Disposition")
        flags = _flags(disp)
        items.append(
            BtmItem(
                name=name,
                item_type=item_type,
                disposition=disp,
                identifier=_field(chunk, "Identifier"),
                developer=_field(chunk, "Developer Name"),
                url=_field(chunk, "URL"),
                executable=_field(chunk, "Executable Path"),
                enabled="enabled" in flags,
                allowed="disallowed" not in flags,
                uid=uid,
                parent=_field(chunk, "Parent Identifier"),
                last_use=_field(chunk, "Last Use"),
            )
        )
    return items


def parse_dumpbtm(text: str) -> List[BtmItem]:
    headers = list(_UID_HEADER.finditer(text))
    if not headers:
        return _parse_section(text, uid="")
    items: List[BtmItem] = []
    for n, h in enumerate(headers):
        end = headers[n + 1].start() if n + 1 < len(headers) else len(text)
        items.extend(_parse_section(text[h.end():end], uid=h.group(1)))
    return items


def read_btm(timeout: int = 25) -> BtmReport:
    report = BtmReport()
    try:
        r = subprocess.run(
            ["sfltool", "dumpbtm"],
            capture_output=True, text=True, timeout=timeout,
        )
    except FileNotFoundError:
        report.error = "sfltool not found"
        return report
    except subprocess.TimeoutExpired:
        report.error = "sfltool dumpbtm timed out"
        return report
    except Exception as e:
        report.error = str(e)
        return report

    if r.returncode != 0 and not r.stdout.strip():
        err = (r.stderr or "").strip() or f"sfltool exit {r.returncode}"
        report.error = err
        return report

    report.raw_available = True
    report.items = parse_dumpbtm(r.stdout)
    if not report.items and r.stdout.strip():
        report.error = "sfltool output not recognised (parsed 0 items); format may have changed"
        report.raw_available = False
    return report


def updater_label(item: BtmItem) -> str:
    """Plist file name (more specific than the shared display name)."""
    return item.url.rsplit("/", 1)[-1] if item.url else (item.identifier or item.name)


def summarize_btm(report: BtmReport, limit: int = 12) -> str:
    if report.error:
        return f"Background Items: could not read ({report.error})"
    lines = [
        f"Background Items (dumpbtm): {len(report.enabled)} running, "
        f"{len(report.blocked)} switched off but still installed",
    ]
    for i in report.blocked_updaters[:limit]:
        lines.append(
            f"  ! Updater switched off: {report.group_name(i)} ({updater_label(i)}) — app won't patch itself"
        )
    leftovers = report.leftover_hints
    if leftovers:
        lines.append("Worth reviewing (leftovers / licence checkers):")
        for i in leftovers[:limit]:
            lines.append(f"  - {i.name}  [{i.item_type.split()[0]}]")
    lines.append(
        "Disable in System Settings → General → Login Items & Extensions."
    )
    return "\n".join(lines)
