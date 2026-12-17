"""
Local threat check — no cloud, no signature subscription.

This is not an antivirus. It:
- Reports Apple XProtect / Gatekeeper / SIP status
- Looks for a built-in list of known Mac PUA/adware leftover paths
- Flags unsigned user LaunchAgents
- Counts quarantined downloads (info)

Known-bad hits can be moved to Trash with --execute.
"""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Set, Tuple, Union

from localclean.core.executor import ExecutionResult, TrashItem, record_moves
from localclean.core.paths import GONE, UNKNOWN, path_state
from localclean.core.scanner import run_du_size


# Paths / glob stems that are leftover adware/PUA on Macs.
# Keep this list conservative: only well-known junk, never browsers or Adobe.
KNOWN_BAD = [
    "~/Library/Application Support/MacKeeper",
    "~/Library/LaunchAgents/com.mackeeper.*",
    "~/Library/LaunchAgents/com.zeobit.*",
    "/Applications/MacKeeper.app",
    "/Applications/Advanced Mac Cleaner.app",
    "/Applications/MacCleaner.app",
    "/Applications/MyCouponPedia.app",
    "~/Library/LaunchAgents/com.pcv.hlpramc.plist",
    "~/Library/Application Support/Genieo",
    "~/Library/LaunchAgents/com.genieo.*",
    "/Applications/Genieo.app",
    "~/Library/Application Support/Conduit",
    "~/Library/LaunchAgents/com.installmac.*",
    "~/Library/LaunchAgents/com.macpaw.CleanMyMac5.Agent.plist",
    "~/Library/LaunchAgents/com.macpaw.CleanMyMac4.Agent.plist",
    "~/Library/Application Support/CleanMyMac X",
    "~/Library/Application Support/CleanMyMac5",
    "/Library/LaunchDaemons/com.macpaw.CleanMyMac*.plist",
    "/Library/LaunchAgents/com.macpaw.CleanMyMac*.plist",
    "/Library/PrivilegedHelperTools/com.macpaw.CleanMyMac*",
    "~/Library/LaunchAgents/com.adobe.GC.Invoker*.plist",
    "~/Library/LaunchAgents/com.adobe.GC.Scheduler*.plist",
]


@dataclass
class ThreatHit:
    title: str
    path: Optional[Path]
    size_bytes: int
    kind: str  # pua | unsigned | status
    note: str
    trashable: bool = False
    needs_admin: bool = False


@dataclass
class ProtectReport:
    xprotect: str = ""
    gatekeeper: str = ""
    sip: str = ""
    quarantined_downloads: int = 0
    hits: List[ThreatHit] = field(default_factory=list)

    @property
    def trashable(self) -> List[ThreatHit]:
        return [h for h in self.hits if h.trashable]


def _sys(cmd: List[str], timeout: int = 8) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or r.stderr or "").strip()
    except Exception:
        return ""


def _xprotect_version() -> str:
    candidates = [
        Path("/Library/Apple/System/Library/CoreServices/XProtect.bundle/Contents/Info.plist"),
        Path("/Library/Apple/System/Library/CoreServices/XProtect.app/Contents/Info.plist"),
        Path("/System/Library/CoreServices/XProtect.bundle/Contents/Info.plist"),
    ]
    payloads = Path("/Library/Apple/System/Library/CoreServices/XProtect.app/Contents/Resources/XProtect.plist")
    for p in candidates:
        if p.exists():
            try:
                data = plistlib.loads(p.read_bytes())
                ver = data.get("CFBundleShortVersionString") or data.get("CFBundleVersion")
                if ver:
                    return str(ver)
            except Exception:
                continue
    # XProtect payloads version (macOS 26+)
    xp = Path("/var/protected/trustd/private/XProtect.bundle/Contents/Info.plist")
    if xp.exists():
        try:
            data = plistlib.loads(xp.read_bytes())
            return str(data.get("CFBundleShortVersionString") or "")
        except Exception:
            pass
    return "present (version unread)" if any(p.exists() for p in candidates) else "not found"


def _expand_bad() -> List[Path]:
    from glob import glob
    found: List[Path] = []
    for pat in KNOWN_BAD:
        for m in glob(str(Path(pat).expanduser())):
            p = Path(m)
            if p.exists():
                found.append(p)
    # unique
    out, seen = [], set()
    for p in found:
        s = str(p)
        if s not in seen:
            seen.add(s)
            out.append(p)
    return out


# Where launchd looks for a program given by name only ("python3").
_LAUNCHD_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def _agent_program(prog: str) -> Tuple[Optional[Path], bool, str]:
    """(program, trashable, note). Program is None when it can't be found.

    Only a full path that is certainly missing makes an agent trashable.
    """
    if "/" not in prog:
        found = shutil.which(prog, path=_LAUNCHD_PATH)
        return (Path(found), False, "") if found else (
            None, False, f"Starts '{prog}' by name only, and it isn't in the standard folders. Check it yourself.")
    pp = Path(prog).expanduser()
    if not pp.is_absolute():
        return None, False, f"Starts '{prog}', which is not a full path. Check it yourself."
    state = path_state(pp)
    if state == GONE:
        return None, True, "Program path missing — leftover agent."
    if state == UNKNOWN:
        return None, False, "macOS won't let localclean see its program, so it may be working. Check it yourself."
    return pp, False, ""


def _unsigned_user_agents() -> List[ThreatHit]:
    hits: List[ThreatHit] = []
    agents = Path.home() / "Library" / "LaunchAgents"
    if not agents.exists():
        return hits
    for plist in agents.glob("*.plist"):
        try:
            data = plistlib.loads(plist.read_bytes())
        except Exception:
            continue
        prog = data.get("Program")
        if not prog:
            args = data.get("ProgramArguments") or []
            prog = args[0] if args else None
        if not prog:
            continue
        pp, trashable, note = _agent_program(str(prog))
        if pp is None:
            hits.append(ThreatHit(
                title=f"{'Broken' if trashable else 'Unclear'} LaunchAgent: {plist.stem}",
                path=plist,
                size_bytes=plist.stat().st_size,
                kind="unsigned",
                note=note,
                trashable=trashable,
            ))
            continue
        if str(pp).startswith("/System/") or str(pp).startswith("/usr/"):
            continue
        assess = _sys(["codesign", "--verify", "--verbose=2", str(pp)], timeout=4)
        # codesign --verify returns 0 on success; stderr contains "valid on disk"
        try:
            r = subprocess.run(
                ["codesign", "--verify", str(pp)],
                capture_output=True, text=True, timeout=4,
            )
            if r.returncode != 0:
                hits.append(ThreatHit(
                    title=f"Unsigned LaunchAgent: {plist.stem}",
                    path=plist,
                    size_bytes=plist.stat().st_size,
                    kind="unsigned",
                    note=f"{pp.name} is not validly signed.",
                    trashable=False,  # review — could be a legit ad-hoc app
                ))
        except Exception:
            continue
    return hits


def _quarantine_count() -> int:
    downloads = Path.home() / "Downloads"
    if not downloads.exists():
        return 0
    n = 0
    try:
        for p in downloads.iterdir():
            try:
                r = subprocess.run(
                    ["xattr", "-p", "com.apple.quarantine", str(p)],
                    capture_output=True, text=True, timeout=2,
                )
                if r.returncode == 0 and r.stdout.strip():
                    n += 1
            except Exception:
                continue
    except PermissionError:
        pass
    return n


def scan_threats() -> ProtectReport:
    report = ProtectReport()
    report.xprotect = _xprotect_version()
    gk = _sys(["spctl", "--status"], timeout=5)
    report.gatekeeper = gk or "unknown"
    sip = _sys(["csrutil", "status"], timeout=5)
    report.sip = sip.split("\n")[0] if sip else "unknown"
    report.quarantined_downloads = _quarantine_count()

    found = _expand_bad()
    extra: List[Path] = []
    for p in found:
        name = p.name
        if "CleanMyMac" in name and "Agent" in name:
            helper = Path("/Library/PrivilegedHelperTools") / name.replace(".plist", "")
            if helper.exists() and helper not in found:
                extra.append(helper)
    found.extend(extra)

    for p in found:
        size = run_du_size(p, timeout=10) or 0
        admin = not os.access(p, os.W_OK)
        note = "Known leftover (local list)."
        if admin:
            note = "Root-owned. macOS will ask for your password to move it to Trash."
        report.hits.append(ThreatHit(
            title=p.name,
            path=p,
            size_bytes=size,
            kind="pua",
            note=note,
            trashable=True,
            needs_admin=admin,
        ))

    report.hits.extend(_unsigned_user_agents())
    return report


def _unload(path: Path) -> None:
    label = path.stem
    if path.suffix == ".plist":
        try:
            label = plistlib.loads(path.read_bytes()).get("Label") or label
        except Exception:
            pass
    uid = os.getuid()
    for spec in (f"system/{label}", f"gui/{uid}/{label}"):
        subprocess.run(
            ["launchctl", "bootout", spec],
            capture_output=True, text=True, timeout=8,
        )


def _free_trash_name(p: Path, trash: Path, taken: Set[str]) -> Path:
    """A name in the Trash that nothing has: not on disk, not promised to another item.

    Compared in lower case, because the Mac's disk treats Foo and foo as one name.
    """
    dest, n = trash / p.name, 1
    while dest.name.lower() in taken or os.path.lexists(dest):
        dest = trash / f"{p.stem} ({n}){p.suffix}"
        n += 1
    taken.add(dest.name.lower())
    return dest


def _admin_trash(items: Sequence[Union[Path, TrashItem]], task_name: str = "admin_removal",
                 result: Optional[ExecutionResult] = None) -> Tuple[bool, str]:
    """Move root-owned files to the user Trash via a one-shot admin dialog.

    Returns (every item is gone from its old place, message). What really moved
    is checked on disk, then saved in a report: in `result`'s report when the
    same cleanup already wrote one.
    """
    trash = Path.home() / ".Trash"
    trash.mkdir(parents=True, exist_ok=True)
    plan = [i if isinstance(i, TrashItem)
            else TrashItem(path=Path(i), size_bytes=0, category="admin", reason=task_name)
            for i in items]
    if not plan:
        return True, "nothing"
    parts: List[str] = []
    dests: List[Path] = []
    taken: Set[str] = set()
    there = [os.path.lexists(i.path) for i in plan]
    for item in plan:
        p = item.path
        _unload(p)
        if p.suffix == ".plist":
            try:
                label = plistlib.loads(p.read_bytes()).get("Label") or p.stem
            except Exception:
                label = p.stem
            parts.append(f"/bin/launchctl bootout system/{shlex.quote(str(label))} 2>/dev/null || true")
        dest = _free_trash_name(p, trash, taken)
        dests.append(dest)
        # -n: never replace anything already in the Trash.
        parts.append(f"/bin/mv -n {shlex.quote(str(p))} {shlex.quote(str(dest))} 2>&1")
    # One failed move must not look like a failed password dialog, so the
    # script always ends well and each item is checked afterwards.
    shell = " ; ".join(parts + ["true"])
    # AppleScript string literal: only \ and " need escaping. json.dumps()
    # turned non-ASCII names ("Café Helper.plist") into \u00e9, which
    # AppleScript doesn't understand, so mv was handed the wrong path.
    literal = '"' + shell.replace("\\", "\\\\").replace('"', '\\"') + '"'
    osa = f"do shell script {literal} with administrator privileges"
    problem = output = ""
    try:
        r = subprocess.run(
            ["osascript", "-e", osa],
            capture_output=True, text=True, timeout=180,
        )
        output = (r.stdout or "").strip()
        if r.returncode != 0:
            err = (r.stderr or r.stdout or "").strip()
            if "-128" in err or "canceled" in err.lower() or "cancelled" in err.lower():
                problem = "Password dialog cancelled — nothing more was moved."
            else:
                problem = err or f"osascript exit {r.returncode}"
    except subprocess.TimeoutExpired:
        problem = "Timed out waiting for the password dialog."

    moved: List[TrashItem] = []
    still: List[Path] = []
    for item, dest, was_there in zip(plan, dests, there):
        if os.path.lexists(item.path):
            still.append(item.path)
        elif was_there and os.path.lexists(dest):
            item.trash_path = dest
            moved.append(item)
    if moved:
        try:
            record_moves(moved, task_name, result)
        except OSError as e:
            return False, f"Moved to Trash, but the undo report could not be saved: {e}"
    if still:
        why = problem or output or "macOS refused"
        return False, f"{len(still)} of {len(plan)} system item(s) not moved: {why}"
    if problem:
        return False, problem
    return True, "Moved to Trash (admin)."


def execute_protect(report: Optional[ProtectReport] = None) -> Tuple[int, List[str]]:
    """Unload + trash leftovers. Root-owned files trigger one admin password dialog."""
    from localclean.core.executor import execute_trash_plan

    report = report or scan_threats()
    user_plan: List[TrashItem] = []
    admin_items: List[TrashItem] = []
    for h in report.trashable:
        if not h.path or not h.path.exists():
            continue
        item = TrashItem(path=h.path, size_bytes=h.size_bytes, category="threat_pua", reason=h.note)
        if os.access(h.path, os.W_OK):
            _unload(h.path)
            user_plan.append(item)
        else:
            admin_items.append(item)

    moved = 0
    errors: List[str] = []
    result: Optional[ExecutionResult] = None
    if user_plan:
        result = execute_trash_plan(
            user_plan, dry_run=False, task_name="protect", force=True,
        )
        moved += result.items_moved
        errors.extend(result.errors)
    if admin_items:
        ok, msg = _admin_trash(admin_items, task_name="protect", result=result)
        still = [i.path for i in admin_items if os.path.lexists(i.path)]
        moved += len(admin_items) - len(still)
        if not ok:
            errors.append(msg)
            errors.extend(f"Still present: {p}" for p in still)
    return moved, errors


def build_protect_plan(report: Optional[ProtectReport] = None) -> List[TrashItem]:
    report = report or scan_threats()
    items: List[TrashItem] = []
    for h in report.trashable:
        if not h.path:
            continue
        items.append(TrashItem(
            path=h.path,
            size_bytes=h.size_bytes,
            category="threat_pua",
            reason=h.note,
        ))
    return items
