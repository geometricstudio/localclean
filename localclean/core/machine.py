"""
Machine profile and truthful health metrics for this Mac.

Tuned for Apple Silicon Mac mini (especially 16 GB M2 Pro on macOS 26+).
Apple's `memory_pressure` "free percentage" counts reclaimable pages as free,
so a 16 GB machine can report 50%+ free while already swapping. We score
swap + compressor occupancy instead.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple


@dataclass
class MachineProfile:
    model_name: str = "Mac"
    model_id: str = ""
    chip: str = ""
    memory_gb: int = 0
    performance_cores: int = 0
    efficiency_cores: int = 0
    logical_cpus: int = 0
    macos_version: str = ""
    macos_name: str = ""
    build: str = ""
    is_apple_silicon: bool = False
    is_mini: bool = False
    firmware: str = ""


@dataclass
class MemorySnapshot:
    total_bytes: int = 0
    apple_free_pct: Optional[int] = None  # memory_pressure "free percentage"
    swap_used_bytes: int = 0
    swap_total_bytes: int = 0
    compressor_occupied_bytes: int = 0  # pages occupied by compressor
    compressor_stored_bytes: int = 0  # uncompressed-equivalent stored
    wired_bytes: int = 0
    pagesize: int = 16384
    pressure: str = "UNKNOWN"  # NORMAL / MODERATE / HIGH / CRITICAL
    advice: List[str] = field(default_factory=list)
    raw_pressure: str = ""


@dataclass
class LoadSnapshot:
    load_1: float = 0.0
    ncpu: int = 1
    ratio: float = 0.0  # load_1 / ncpu
    pressure: str = "NORMAL"


@dataclass
class StorageSnapshot:
    total_bytes: int = 0
    free_bytes: int = 0
    free_pct: float = 0.0
    smart: str = ""


def _sysctl(name: str) -> str:
    try:
        r = subprocess.run(
            ["sysctl", "-n", name],
            capture_output=True, text=True, timeout=3,
        )
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _sw_vers() -> Tuple[str, str, str]:
    product = version = build = ""
    try:
        r = subprocess.run(["sw_vers"], capture_output=True, text=True, timeout=3)
        for line in r.stdout.splitlines():
            if line.startswith("ProductName:"):
                product = line.split(":", 1)[1].strip()
            elif line.startswith("ProductVersion:"):
                version = line.split(":", 1)[1].strip()
            elif line.startswith("BuildVersion:"):
                build = line.split(":", 1)[1].strip()
    except Exception:
        pass
    return product, version, build


def macos_major(version: str) -> int:
    try:
        return int(version.split(".")[0])
    except (ValueError, AttributeError):
        return 0


def macos_marketing_name(version: str) -> str:
    major = version.split(".")[0] if version else ""
    names = {
        "26": "Tahoe",
        "15": "Sequoia",
        "14": "Sonoma",
        "13": "Ventura",
    }
    return names.get(major, "")


def detect_machine() -> MachineProfile:
    profile = MachineProfile()
    profile.logical_cpus = os.cpu_count() or 1
    profile.is_apple_silicon = platform.machine() == "arm64"
    profile.chip = _sysctl("machdep.cpu.brand_string") or platform.processor()
    try:
        mem = int(_sysctl("hw.memsize") or "0")
        profile.memory_gb = round(mem / (1024 ** 3))
    except ValueError:
        profile.memory_gb = 0

    product, version, build = _sw_vers()
    profile.macos_version = version
    profile.build = build
    profile.macos_name = macos_marketing_name(version)

    # Hardware overview (best-effort, fast)
    try:
        r = subprocess.run(
            ["system_profiler", "SPHardwareDataType"],
            capture_output=True, text=True, timeout=8,
        )
        for line in r.stdout.splitlines():
            s = line.strip()
            if s.startswith("Model Name:"):
                profile.model_name = s.split(":", 1)[1].strip()
            elif s.startswith("Model Identifier:"):
                profile.model_id = s.split(":", 1)[1].strip()
            elif s.startswith("Chip:"):
                profile.chip = s.split(":", 1)[1].strip()
            elif s.startswith("System Firmware Version:"):
                profile.firmware = s.split(":", 1)[1].strip()
            elif s.startswith("Total Number of Cores:"):
                # e.g. "10 (6 Performance and 4 Efficiency)"
                m = re.search(
                    r"(\d+)\s*\((\d+)\s*Performance and (\d+)\s*Efficiency\)",
                    s,
                )
                if m:
                    profile.logical_cpus = int(m.group(1)) or profile.logical_cpus
                    profile.performance_cores = int(m.group(2))
                    profile.efficiency_cores = int(m.group(3))
    except Exception:
        pass

    profile.is_mini = "mini" in profile.model_name.lower()
    if not profile.chip and profile.is_apple_silicon:
        profile.chip = "Apple Silicon"
    return profile


def _parse_bytes_from_sysctl_swap(blob: str) -> Tuple[int, int]:
    """Parse `sysctl vm.swapusage` → (used_bytes, total_bytes)."""
    # vm.swapusage: total = 3072.00M  used = 1964.38M  free = 1107.62M  (encrypted)
    def _to_bytes(num: str, unit: str) -> int:
        n = float(num)
        u = unit.upper()
        if u.startswith("G"):
            return int(n * 1024 ** 3)
        if u.startswith("M"):
            return int(n * 1024 ** 2)
        if u.startswith("K"):
            return int(n * 1024)
        return int(n)

    used = total = 0
    m_total = re.search(r"total\s*=\s*([\d.]+)([KMG])", blob, re.I)
    m_used = re.search(r"used\s*=\s*([\d.]+)([KMG])", blob, re.I)
    if m_total:
        total = _to_bytes(m_total.group(1), m_total.group(2))
    if m_used:
        used = _to_bytes(m_used.group(1), m_used.group(2))
    return used, total


def _vm_stat_pages(label: str, blob: str) -> int:
    m = re.search(rf"{re.escape(label)}:\s+([\d.]+)", blob)
    if not m:
        return 0
    return int(float(m.group(1).rstrip(".")))


def read_memory() -> MemorySnapshot:
    snap = MemorySnapshot()
    try:
        snap.total_bytes = int(_sysctl("hw.memsize") or "0")
    except ValueError:
        snap.total_bytes = 0

    try:
        mp = subprocess.run(
            ["memory_pressure"], capture_output=True, text=True, timeout=8,
        )
        snap.raw_pressure = (mp.stdout or "").strip()
    except Exception:
        snap.raw_pressure = ""

    if snap.raw_pressure:
        m = re.search(
            r"System-wide memory free percentage:\s*(\d+)%", snap.raw_pressure
        )
        if m:
            snap.apple_free_pct = int(m.group(1))
        mps = re.search(r"page size of (\d+)", snap.raw_pressure)
        if mps:
            snap.pagesize = int(mps.group(1))
        m_comp = re.search(
            r"Pages used by compressor:\s*(\d+)", snap.raw_pressure
        )
        if m_comp:
            snap.compressor_occupied_bytes = int(m_comp.group(1)) * snap.pagesize
        m_wired = re.search(r"Pages wired down:\s*(\d+)", snap.raw_pressure)
        if m_wired:
            snap.wired_bytes = int(m_wired.group(1)) * snap.pagesize

    swap_blob = _sysctl("vm.swapusage")
    if swap_blob:
        snap.swap_used_bytes, snap.swap_total_bytes = _parse_bytes_from_sysctl_swap(
            swap_blob
        )

    try:
        vm = subprocess.run(
            ["vm_stat"], capture_output=True, text=True, timeout=5,
        ).stdout
        stored = _vm_stat_pages("Pages stored in compressor", vm)
        occupied = _vm_stat_pages("Pages occupied by compressor", vm)
        if occupied and not snap.compressor_occupied_bytes:
            snap.compressor_occupied_bytes = occupied * snap.pagesize
        if stored:
            snap.compressor_stored_bytes = stored * snap.pagesize
        wired = _vm_stat_pages("Pages wired down", vm)
        if wired and not snap.wired_bytes:
            snap.wired_bytes = wired * snap.pagesize
    except Exception:
        pass

    # Score for 16 GB unified-memory machines. Swap and compressor are the
    # honest signals; Apple's free% is shown but not used for pressure.
    gb_swap = snap.swap_used_bytes / (1024 ** 3)
    gb_comp = snap.compressor_occupied_bytes / (1024 ** 3)
    mem_gb = snap.total_bytes / (1024 ** 3) if snap.total_bytes else 16

    if gb_swap >= 2.0 or gb_comp >= 4.0:
        snap.pressure = "CRITICAL"
    elif gb_swap >= 1.0 or gb_comp >= 3.0:
        snap.pressure = "HIGH"
    elif gb_swap >= 0.25 or gb_comp >= 1.5:
        snap.pressure = "MODERATE"
    else:
        snap.pressure = "NORMAL"

    # Extra: if Apple free% is very low, never call it NORMAL
    if snap.apple_free_pct is not None and snap.apple_free_pct < 15:
        if snap.pressure == "NORMAL":
            snap.pressure = "HIGH"

    snap.advice = _memory_advice(snap, mem_gb)
    return snap


def _memory_advice(snap: MemorySnapshot, mem_gb: float) -> List[str]:
    lines: List[str] = []
    tight = mem_gb <= 18
    if snap.pressure in ("HIGH", "CRITICAL"):
        lines.append("Unified memory is under real pressure (swap and/or compressor).")
        lines.append("Safe next steps:")
        lines.append("  • localclean memory            — see which apps are using RAM")
        lines.append("  • localclean memory --relieve  — preview a safe cache purge")
        lines.append("  • Quit Chrome / Edge with many tabs (usually the #1 hog on 16 GB)")
        lines.append("  • Quit unused Adobe apps, Figma, LM Studio, or Citrix")
        if tight:
            lines.append("  • Lightroom + Photoshop together can use 12–14 GB on this Mini")
    elif snap.pressure == "MODERATE":
        lines.append("Memory is workable but the compressor is busy. Avoid opening another heavy app.")
    else:
        lines.append("Memory pressure looks manageable right now.")

    if tight:
        lines.append("16 GB M-series tips: Safari over Chrome, one Adobe app at a time, don't leave LM Studio loaded.")
    return lines


def read_load(ncpu: Optional[int] = None) -> LoadSnapshot:
    snap = LoadSnapshot()
    snap.ncpu = ncpu or os.cpu_count() or 1
    raw = _sysctl("vm.loadavg")
    # { 2.51 2.19 2.18 }
    parts = raw.replace("{", "").replace("}", "").split()
    try:
        snap.load_1 = float(parts[0]) if parts else 0.0
    except ValueError:
        snap.load_1 = 0.0
    snap.ratio = snap.load_1 / max(snap.ncpu, 1)
    # Ratio is utilisation-ish. 0.7 ≈ busy, 1.2 ≈ overloaded.
    if snap.ratio >= 1.2:
        snap.pressure = "CRITICAL"
    elif snap.ratio >= 0.70:
        snap.pressure = "HIGH"
    elif snap.ratio >= 0.45:
        snap.pressure = "MODERATE"
    else:
        snap.pressure = "NORMAL"
    return snap


def read_storage() -> StorageSnapshot:
    snap = StorageSnapshot()
    try:
        total, used, free = shutil.disk_usage("/System/Volumes/Data")
    except Exception:
        try:
            total, used, free = shutil.disk_usage("/")
        except Exception:
            return snap
    snap.total_bytes = total
    snap.free_bytes = free
    snap.free_pct = (free / total) * 100 if total else 0.0
    try:
        info = subprocess.run(
            ["diskutil", "info", "/"], capture_output=True, text=True, timeout=6,
        ).stdout
        if "SMART Status: Verified" in info:
            snap.smart = "Verified"
        elif "SMART Status:" in info:
            for line in info.splitlines():
                if "SMART Status:" in line:
                    snap.smart = line.split(":", 1)[1].strip()
                    break
    except Exception:
        pass
    return snap


def uptime_days() -> Optional[int]:
    try:
        up = subprocess.run(
            ["uptime"], capture_output=True, text=True, timeout=5,
        ).stdout
        m = re.search(r"(\d+)\s*day", up)
        if m:
            return int(m.group(1))
        return 0
    except Exception:
        return None


def sleep_blockers() -> int:
    try:
        assertions = subprocess.run(
            ["pmset", "-g", "assertions"],
            capture_output=True, text=True, timeout=6,
        ).stdout
        return assertions.count("PreventSystemSleep") + assertions.count("ExternalMedia")
    except Exception:
        return 0


def human_bytes(num_bytes: int) -> str:
    n = float(num_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024.0:
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} PB"


def profile_label(p: MachineProfile) -> str:
    bits = [p.model_name or "Mac"]
    if p.chip:
        bits.append(p.chip)
    if p.memory_gb:
        bits.append(f"{p.memory_gb} GB")
    os_label = "macOS"
    if p.macos_name:
        os_label = f"macOS {p.macos_name} {p.macos_version}".strip()
    elif p.macos_version:
        os_label = f"macOS {p.macos_version}"
    bits.append(os_label)
    return " · ".join(bits)
