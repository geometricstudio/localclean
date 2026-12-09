"""
Mac Mini Health Score — single implementation used by health/check/smartscan.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from localclean.core.machine import (
    LoadSnapshot,
    MachineProfile,
    MemorySnapshot,
    StorageSnapshot,
    detect_machine,
    read_load,
    read_memory,
    read_storage,
    sleep_blockers,
    uptime_days,
)


@dataclass
class ChecklistRow:
    area: str
    status: str  # ok / warn / bad / unknown
    details: str
    action: str = ""


@dataclass
class HealthReport:
    score: int
    label: str
    color: str
    checklist: List[ChecklistRow] = field(default_factory=list)
    profile: Optional[MachineProfile] = None
    memory: Optional[MemorySnapshot] = None
    load: Optional[LoadSnapshot] = None
    storage: Optional[StorageSnapshot] = None


def _badge(status: str) -> str:
    return {"ok": "✅", "warn": "⚠️", "bad": "❌", "info": "ℹ️", "unknown": "⚠️"}.get(status, "⚠️")


def compute_health() -> HealthReport:
    profile = detect_machine()
    memory = read_memory()
    load = read_load(ncpu=profile.logical_cpus or None)
    storage = read_storage()

    score = 100
    rows: List[ChecklistRow] = []

    days = uptime_days()
    if days is None:
        rows.append(ChecklistRow("Uptime", "unknown", "Unknown"))
    elif days > 21:
        score -= 18
        rows.append(ChecklistRow("Uptime", "bad", f"{days} days", "Restart soon — swap and daemons accumulate"))
    elif days > 10:
        score -= 10
        rows.append(ChecklistRow("Uptime", "warn", f"{days} days", "Restart in the next few days"))
    else:
        rows.append(ChecklistRow("Uptime", "ok", f"{days} days", "Good"))

    all_blockers = sleep_blockers()
    blockers = [b for b in all_blockers if not b.expected]
    if blockers:
        def _age(b):
            h, m = divmod(b.age_s // 60, 60)
            return f"{h}h {m:02d}m" if h else f"{m}m"
        names = ", ".join(b.label for b in blockers)
        listing = "\n".join(f"• {b.label} — {_age(b)}" for b in blockers)
        long_held = [b for b in blockers if b.age_s >= 30 * 60]
        advice = (f"{listing}\n\nThese stop the Mac sleeping when you walk away. "
                  "Quit the app, eject the drive, or check: pmset -g assertions")
        if len(long_held) >= 3:
            score -= 15
            rows.append(ChecklistRow("Sleep Prevention", "bad", names, advice))
        else:
            score -= 8
            rows.append(ChecklistRow("Sleep Prevention", "warn", names, advice))
    else:
        rows.append(ChecklistRow("Sleep Prevention", "ok", "Normal"))
    # Things you keep on on purpose: a note (no score change) so you can still see them.
    for b in (b for b in all_blockers if b.expected):
        if b.label == "Live Captions on":
            rows.append(ChecklistRow(
                "Live Captions", "info", "on — Mac won't sleep while it runs",
                "Live Captions keeps the microphone open and the Mac awake. That's fine while you need it.\n\n"
                "To switch it off: press Option-Command-F5 and untick it, or use "
                "System Settings → Accessibility.",
            ))
        elif b.kind == "ExternalMedia":
            rows.append(ChecklistRow(
                "External drive", "info", "mounted — Mac may not sleep",
                "You've marked a connected drive as expected. Eject it in Finder when "
                "you want the Mac to sleep. (Set in config.toml under sleep → expected.)",
            ))
        else:
            rows.append(ChecklistRow(
                b.label, "info", "keeping the Mac awake (expected)",
                "Marked as expected in config.toml under sleep → expected.",
            ))

    if storage.total_bytes:
        if storage.free_pct < 15:
            score -= 20
            rows.append(ChecklistRow("Storage", "bad", f"{storage.free_pct:.0f}% free", "Urgent cleanup — localclean scan"))
        elif storage.free_pct < 25:
            score -= 10
            rows.append(ChecklistRow("Storage", "warn", f"{storage.free_pct:.0f}% free", "localclean scan / localclean large"))
        else:
            extra = f" · SMART {storage.smart}" if storage.smart else ""
            rows.append(ChecklistRow("Storage", "ok", f"{storage.free_pct:.0f}% free{extra}", "Healthy"))
    else:
        rows.append(ChecklistRow("Storage", "unknown", "Unknown"))

    # Memory: swap + compressor, not Apple's free%
    from localclean.core.machine import human_bytes
    mem_detail = (
        f"{memory.pressure}"
        f" · swap {human_bytes(memory.swap_used_bytes)}"
        f"{' (left over)' if getattr(memory, 'stale_swap', False) else ''}"
        f" · compressor {human_bytes(memory.compressor_occupied_bytes)}"
    )
    if memory.apple_free_pct is not None:
        mem_detail += f" · Apple free {memory.apple_free_pct}%"
    if memory.pressure == "CRITICAL":
        score -= 20
        rows.append(ChecklistRow("Memory", "bad", mem_detail, "localclean memory  then  localclean memory --relieve"))
    elif memory.pressure == "HIGH":
        score -= 12
        rows.append(ChecklistRow("Memory", "warn", mem_detail, "localclean memory"))
    elif memory.pressure == "MODERATE":
        score -= 6
        rows.append(ChecklistRow("Memory", "warn", mem_detail, "Watch with localclean memory"))
    else:
        rows.append(ChecklistRow("Memory", "ok", mem_detail, "Good"))

    load_detail = f"{load.load_1:.2f} load / {load.ncpu} cores ({load.ratio:.0%} busy)"
    if load.pressure == "CRITICAL":
        score -= 12
        rows.append(ChecklistRow("Load", "bad", load_detail, "localclean memory  (top apps)"))
    elif load.pressure == "HIGH":
        score -= 6
        rows.append(ChecklistRow("Load", "warn", load_detail, ""))
    else:
        rows.append(ChecklistRow("Load", "ok", load_detail, ""))

    try:
        from localclean.maintenance.updates import health_row, load_cache, read_auto_settings
        status, details, action, penalty = health_row(load_cache(), read_auto_settings())
        score -= penalty
        rows.append(ChecklistRow("Security updates", status, details, action))
    except Exception:
        rows.append(ChecklistRow("Security updates", "unknown", "Unknown", "localclean updates"))

    try:
        agents_dir = Path.home() / "Library" / "LaunchAgents"
        count = len(list(agents_dir.glob("*.plist"))) if agents_dir.exists() else 0
        if count > 8:
            score -= 8
            rows.append(ChecklistRow("Launch Agents", "warn", f"{count} user agents", "localclean agents"))
        else:
            rows.append(ChecklistRow("Launch Agents", "ok", f"{count} user agents", "Reasonable"))
    except Exception:
        rows.append(ChecklistRow("Launch Agents", "unknown", "Unknown"))

    score = max(0, min(100, score))
    if score >= 85:
        label, color = "Excellent", "green"
    elif score >= 70:
        label, color = "Good", "green"
    elif score >= 55:
        label, color = "Okay", "yellow"
    else:
        label, color = "Needs attention", "red"

    try:
        from localclean.core.history import record_health
        record_health(
            score=score,
            memory=memory.pressure if memory else "",
            swap_bytes=memory.swap_used_bytes if memory else 0,
            free_pct=storage.free_pct if storage else 0.0,
        )
    except Exception:
        pass

    return HealthReport(
        score=score,
        label=label,
        color=color,
        checklist=rows,
        profile=profile,
        memory=memory,
        load=load,
        storage=storage,
    )


def badge(status: str) -> str:
    return _badge(status)
