"""
Safe, local macOS maintenance & performance tasks.

All tasks are designed to be:
- Non-destructive where possible (or clearly labeled)
- Reversible or low-impact
- Transparent (exact commands shown)
- Dry-run friendly by default

These complement the junk scanning (caches, logs, trash) with system-level tuning.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, List, Optional


def _agents_summary() -> str:
    # Imported when run: get_agents_summary was never imported here, so the
    # "login_items" task crashed with NameError.
    from localclean.maintenance.agents import get_agents_summary
    return get_agents_summary()


class Safety(str, Enum):
    SAFE = "safe"           # No sudo, low risk, reversible
    NEEDS_SUDO = "sudo"     # Requires sudo, still considered safe when explained
    MODERATE = "moderate"   # Can have side effects (e.g. temporary UI glitches)
    ADVANCED = "advanced"   # Use with understanding (Spotlight reindex, etc.)


@dataclass
class MaintenanceTask:
    key: str
    name: str
    description: str
    why_useful: str
    safety: Safety
    commands: List[str] = field(default_factory=list)
    # Optional custom function for more complex / diagnostic tasks
    run_func: Optional[Callable[[bool], str]] = None
    requires_confirmation: bool = False
    estimated_impact: str = ""  # e.g. "Frees RAM, may help network weirdness"


# =============================================================================
# Individual task implementations (some are command lists, some are functions)
# =============================================================================

def _memory_pressure_report(dry_run: bool) -> str:
    """Diagnostic + actionable advice for low RAM (swap + compressor, not Apple free %)."""
    from localclean.core.machine import detect_machine, human_bytes, profile_label, read_memory
    from localclean.maintenance.ram import collect_app_ram

    snap = read_memory()
    profile = detect_machine()
    lines = [
        profile_label(profile),
        f"Pressure: {snap.pressure}  (swap + compressor, not Apple's free %)",
        f"Swap used: {human_bytes(snap.swap_used_bytes)} / {human_bytes(snap.swap_total_bytes)}",
        f"Compressor occupied: {human_bytes(snap.compressor_occupied_bytes)}",
    ]
    if snap.apple_free_pct is not None:
        lines.append(
            f"Apple free %: {snap.apple_free_pct}%  "
            "(often looks fine while swap is already active)"
        )
    lines.append("")
    lines.extend(snap.advice)
    apps = collect_app_ram(top_n=8)
    if apps:
        lines.append("")
        lines.append("Top unified-memory consumers:")
        for a in apps:
            hint = f"  — {a.hint}" if a.hint else ""
            lines.append(f"  {a.label:<28} {human_bytes(a.rss_bytes):>10}  ({a.pids} procs){hint}")
    return "\n".join(lines)


def _top_hogs(dry_run: bool) -> str:
    """Show top memory/CPU using psutil (already a dependency)."""
    try:
        import psutil
        procs = []
        for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            try:
                info = p.info
                mem = info.get("memory_info")
                mem_mb = mem.rss / (1024 * 1024) if mem else 0
                procs.append({
                    "name": info.get("name", "?"),
                    "pid": info.get("pid"),
                    "mem_mb": round(mem_mb, 1),
                    "cpu": info.get("cpu_percent", 0),
                })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        procs.sort(key=lambda x: x["mem_mb"], reverse=True)
        lines = ["Top memory consumers (current snapshot):"]
        for p in procs[:8]:
            lines.append(f"  {p['name']:<25} PID {p['pid']:<6}  {p['mem_mb']:>7.1f} MB   CPU {p['cpu']:>5.1f}%")
        return "\n".join(lines)
    except Exception as e:
        return f"Could not gather process info: {e}"


def _tmutil_snapshots(dry_run: bool) -> str:
    """List local Time Machine snapshots (can be huge on APFS)."""
    from localclean.maintenance.snapshots import SnapshotListError, list_local_snapshots
    try:
        snaps = list_local_snapshots()
    except SnapshotListError as e:
        return f"Could not query Time Machine snapshots: {e}"
    if not snaps:
        return "No local Time Machine snapshots found."
    return "Local Time Machine snapshots:\n" + "\n".join(s.name for s in snaps)


# =============================================================================
# Task Registry — the source of truth
# =============================================================================

TASKS: List[MaintenanceTask] = [
    MaintenanceTask(
        key="dns",
        name="Flush DNS Cache",
        description="Clears the local DNS resolver cache.",
        why_useful="Fixes stale DNS entries after network changes, VPN flips, or 'site won't load' issues. Very safe and fast.",
        safety=Safety.NEEDS_SUDO,
        commands=[
            "sudo dscacheutil -flushcache",
            "sudo killall -HUP mDNSResponder",
        ],
        estimated_impact="Immediate network freshness. Negligible disk/RAM impact.",
    ),
    MaintenanceTask(
        key="quicklook",
        name="Reset Quick Look",
        description="Resets Quick Look generators and clears its cache.",
        why_useful="Fixes broken or outdated file previews in Finder (especially after installing new apps or file types).",
        safety=Safety.SAFE,
        commands=[
            "qlmanage -r",
            "qlmanage -r cache",
        ],
        estimated_impact="Small amount of disk space + fixes preview glitches.",
    ),
    MaintenanceTask(
        key="launchservices",
        name="Rebuild Launch Services (Safe)",
        description="Re-scans apps and rebuilds the database used for 'Open With' menus and file type associations.",
        why_useful="Fixes duplicate/broken 'Open With' entries, wrong app icons, or apps not appearing in menus. Common after moving/deleting many apps.",
        safety=Safety.MODERATE,
        commands=[
            # Safer modern form (no full -kill in recent macOS)
            "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister "
            "-r -f -u -v -domain local -domain system -domain user",
            "killall Dock",
            "killall Finder",
        ],
        estimated_impact="May cause temporary 'Open With' menu to be empty or slow for a minute while it rebuilds. Usually no reboot needed.",
        requires_confirmation=True,
    ),
    MaintenanceTask(
        key="fonts",
        name="Refresh Font Caches",
        description="Clears user font cache (and optionally system).",
        why_useful="Fixes missing/corrupt fonts, duplicate font entries in apps, or slow font menus in Adobe apps, Word, etc.",
        safety=Safety.SAFE,
        commands=[
            "atsutil databases -removeUser",
            # System font cache is more aggressive:
            # "sudo atsutil databases -remove",
            "killall -HUP fontd",
        ],
        estimated_impact="Small. Fonts will re-cache on next use. Fixes many creative app font problems.",
    ),
    MaintenanceTask(
        key="adobe",
        name="Adobe Creative Cloud Cache Cleanup",
        description="Targets known large, safe-to-clear Adobe cache and temp folders (Media Cache, Camera Raw, InDesign, Common, etc.).",
        why_useful="Adobe apps (Photoshop, Premiere, InDesign, Lightroom, etc.) are notorious for accumulating gigabytes of cache and media preview files. One of the highest-ROI cleanups for creative users.",
        safety=Safety.SAFE,
        # These are the locations we will later map to precise send2trash calls.
        # Lightroom catalog + previews are deliberately excluded (high user data risk).
        commands=[
            "# High-value safe-to-clear Adobe locations (precise deletion coming):",
            "~/Library/Caches/Adobe*",
            "~/Library/Caches/Adobe Camera Raw*",
            "~/Library/Caches/com.adobe.*",
            "~/Library/Application Support/Adobe/Common/Media Cache*",
            "~/Library/Application Support/Adobe/Common/PTX*",
            "~/Library/Application Support/Adobe/Common/Plug-ins Cache",
        ],
        estimated_impact="Often reclaims 1–10+ GB for heavy Creative Cloud users. Very high value on this machine.",
        requires_confirmation=True,
    ),
    MaintenanceTask(
        key="memory",
        name="Memory Pressure Report",
        description="Shows current system memory pressure and top consumers (read-only diagnostic).",
        why_useful="Apple Silicon memory management is excellent, but knowing what's using RAM helps decide whether to quit heavy apps (Chrome, Lightroom, Figma, etc.).",
        safety=Safety.SAFE,
        run_func=_memory_pressure_report,
        estimated_impact="Diagnostic only — no changes made.",
    ),
    MaintenanceTask(
        key="hogs",
        name="Top Resource Hogs",
        description="Snapshot of processes using the most memory and CPU right now.",
        why_useful="Quick visibility into what's actually slowing things down or using battery/RAM.",
        safety=Safety.SAFE,
        run_func=_top_hogs,
        estimated_impact="Diagnostic only.",
    ),
    MaintenanceTask(
        key="tm_snapshots",
        name="Time Machine Local Snapshots",
        description="Lists (and can thin) local APFS snapshots created by Time Machine.",
        why_useful="These invisible local snapshots can consume tens of GB when your disk is nearly full. macOS is supposed to auto-purge them, but sometimes doesn't aggressively enough.",
        safety=Safety.SAFE,
        run_func=_tmutil_snapshots,
        # Thinning command is powerful — we will only show the list for now and document the thin command.
        estimated_impact="Can free significant space when disk is >85-90% full. Use with care.",
    ),
    # === High value: Login Items & Launch Agents ===
    MaintenanceTask(
        key="launch_agents",
        name="User Launch Agents",
        description="Inspect and optionally disable your user LaunchAgents (~Library/LaunchAgents).",
        why_useful="Many apps install persistent background processes here. Disabling unused ones is one of the best 'feels faster' improvements.",
        safety=Safety.MODERATE,
        run_func=lambda dry_run: _agents_summary(),
        estimated_impact="Can dramatically reduce background CPU / battery / memory use.",
        requires_confirmation=True,
    ),
    MaintenanceTask(
        key="login_items",
        name="Login Items (System Events)",
        description="List items that automatically open when you log in (best effort on modern macOS).",
        why_useful="Often the real cause of slow boot and constant background activity.",
        safety=Safety.SAFE,
        run_func=lambda dry_run: "\n".join(_agents_summary().splitlines()[-10:]) or "See full agents output",
        estimated_impact="Diagnostic + guidance for manual removal in System Settings.",
    ),
    # === Very high value: App Uninstaller ===
    MaintenanceTask(
        key="uninstall",
        name="App Uninstaller",
        description="Interactively select any app and completely remove all its leftovers (caches, containers, preferences, launch agents, etc.).",
        why_useful="One of the most effective ways to reclaim space and stop background processes from uninstalled or unwanted apps. Uses Bundle ID matching for precision.",
        safety=Safety.MODERATE,
        estimated_impact="Often reclaims 100MB–several GB per app + eliminates leftover daemons and login items.",
        requires_confirmation=True,
    ),
    # === Low RAM relief for 16GB machines ===
    MaintenanceTask(
        key="memory_relief",
        name="Low RAM Relief (Safe Cache Purge)",
        description="When you run it (especially on 16GB machines), clears the safest caches (user caches, logs, browser, Adobe) to help with RAM pressure. Explicit, not automatic.",
        why_useful="On 16GB M2/M3/M4 minis, clearing certain caches is one of the safest ways to get breathing room without closing apps or losing work.",
        safety=Safety.SAFE,
        estimated_impact="Can free 1–6+ GB of combined RAM + swap pressure depending on workload.",
        requires_confirmation=True,
    ),
    # === Perceived smoothness / responsiveness ===
    MaintenanceTask(
        key="smooth",
        name="Smoothness & Responsiveness Tune",
        description="Curated set of safe actions that often improve perceived speed and UI responsiveness on Mac minis (font caches, Launch Services, safe cache relief, background agent review).",
        why_useful="On 16GB M2 Pro minis, the biggest 'feels faster' wins usually come from reducing background wake-ups and clearing stale caches, not magic optimizations.",
        safety=Safety.SAFE,
        estimated_impact="Often the most noticeable day-to-day improvement for minis without closing apps.",
        requires_confirmation=True,
    ),
]


def get_task(key: str) -> Optional[MaintenanceTask]:
    for t in TASKS:
        if t.key == key:
            return t
    return None


def list_tasks() -> List[MaintenanceTask]:
    return TASKS.copy()
