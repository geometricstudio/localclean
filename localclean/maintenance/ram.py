"""
Per-app RAM advisor for 16 GB unified-memory Macs.

Groups helper processes (Chrome Helper, Adobe crash reporters, etc.)
so the user sees a cost-of-keeping-this-open ranking, not a raw ps list.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass
class AppRam:
    label: str
    rss_bytes: int
    pids: int
    hint: str = ""


# First matching pattern wins. Keep specific before generic.
GROUP_RULES: List[Tuple[str, str, str]] = [
    (r"t3 code|t3-code", "T3 Code",
     "This editor. Expected; helpers add up while a session is running."),
    (r"google chrome|chromium", "Google Chrome",
     "Biggest 16 GB killer. Close tabs or switch to Safari."),
    (r"brave browser", "Brave", "Chromium — many tabs add up fast."),
    (r"microsoft edge", "Microsoft Edge", "Chromium. Close unused profiles/tabs."),
    (r"^arc$|arc helper", "Arc", "Chromium-based. Hibernate unused spaces."),
    (r"safari|com\.apple\.WebKit", "Safari", "Usually lighter than Chrome. Still costs RAM with many tabs."),
    (r"photoshop", "Adobe Photoshop", "Often 4–8 GB alone. Quit if not actively editing."),
    (r"lightroom", "Adobe Lightroom", "Catalog + previews. Don't pair with Photoshop on 16 GB."),
    (r"premiere|media encoder", "Adobe Premiere / Media Encoder", "Video cache + RAM. Quit after export."),
    (r"after effects", "Adobe After Effects", "Heavy. Quit when idle."),
    (r"illustrator|indesign|acrobat|creative cloud|adobe", "Adobe (other)",
     "Creative Cloud helpers add up. Review with: localclean agents"),
    (r"figma", "Figma", "Electron. Close unused files/tabs."),
    (r"lm studio|lms ", "LM Studio", "Local models sit in unified memory. Unload when idle."),
    (r"citrix", "Citrix Workspace", "Always-on Mini tax. Disable if you don't need it today."),
    (r"grammarly", "Grammarly", "Background shepherd. Keep if you use it."),
    (r"microsoft teams|teams classic", "Microsoft Teams", "Electron. Quit when not in meetings."),
    (r"onedrive", "OneDrive", "File provider. Fine unless syncing huge trees."),
    (r"cursor", "Cursor", "Electron IDE. Caches rebuild; the app itself is the RAM."),
    (r"code helper|^code$|visual studio code", "VS Code", "Electron IDE."),
    (r"windowserver", "WindowServer", "System display server. Not quitable."),
    (r"kernel_task", "kernel_task", "System. High use often means memory pressure / thermal."),
    (r"logi", "Logitech Options+", "Peripherals. Keep if you use the mouse/keyboard."),
]


def _group_for(name: str) -> Tuple[str, str]:
    low = name.lower()
    for pat, label, hint in GROUP_RULES:
        if re.search(pat, low, re.I):
            return label, hint
    return name, ""


def collect_app_ram(top_n: int = 12) -> List[AppRam]:
    try:
        import psutil
    except ImportError:
        return []

    buckets = defaultdict(lambda: {"rss": 0, "pids": 0, "hint": ""})
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            info = p.info
            name = info.get("name") or "?"
            mem = info.get("memory_info")
            rss = mem.rss if mem else 0
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        label, hint = _group_for(name)
        buckets[label]["rss"] += rss
        buckets[label]["pids"] += 1
        if hint:
            buckets[label]["hint"] = hint

    ranked = sorted(buckets.items(), key=lambda kv: kv[1]["rss"], reverse=True)
    out: List[AppRam] = []
    for label, data in ranked[:top_n]:
        out.append(
            AppRam(
                label=label,
                rss_bytes=data["rss"],
                pids=data["pids"],
                hint=data["hint"],
            )
        )
    return out
