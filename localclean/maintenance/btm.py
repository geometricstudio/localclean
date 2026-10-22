"""
Background Task Management (sfltool dumpbtm), macOS 26+.

`sfltool dump-login-items` was removed in macOS 26. Background Items,
login items, and SMAppService helpers now live in dumpbtm.
We list them. We never auto-disable SMAppService items (System Settings).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional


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


@dataclass
class BtmReport:
    items: List[BtmItem] = field(default_factory=list)
    error: str = ""
    raw_available: bool = False

    @property
    def enabled(self) -> List[BtmItem]:
        return [i for i in self.items if i.enabled]

    @property
    def leftover_hints(self) -> List[BtmItem]:
        """Items that are usually safe to review for removal."""
        patterns = (
            "cleanmymac", "macpaw", "uninstaller", "agsservice",
            "agcinvoker", "adobe.gc", "armdc",
        )
        out = []
        for i in self.enabled:
            blob = f"{i.name} {i.identifier} {i.developer}".lower()
            if any(p in blob for p in patterns):
                out.append(i)
        return out


def _field(chunk: str, key: str) -> str:
    m = re.search(rf"^\s*{re.escape(key)}:\s*(.*)$", chunk, re.M)
    if not m:
        return ""
    val = m.group(1).strip()
    if val in ("(null)", "null"):
        return ""
    return val


def parse_dumpbtm(text: str) -> List[BtmItem]:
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
        enabled = "enabled" in disp.lower() and "disabled" not in disp.lower()
        items.append(
            BtmItem(
                name=name,
                item_type=item_type,
                disposition=disp,
                identifier=_field(chunk, "Identifier"),
                developer=_field(chunk, "Developer Name"),
                url=_field(chunk, "URL"),
                executable=_field(chunk, "Executable Path"),
                enabled=enabled,
            )
        )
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


def summarize_btm(report: BtmReport, limit: int = 12) -> str:
    if report.error:
        return f"Background Items: could not read ({report.error})"
    enabled = report.enabled
    lines = [
        f"Background Items (dumpbtm): {len(enabled)} enabled / {len(report.items)} total",
    ]
    leftovers = report.leftover_hints
    if leftovers:
        lines.append("Worth reviewing (leftovers / licence checkers):")
        for i in leftovers[:limit]:
            lines.append(f"  - {i.name}  [{i.item_type.split()[0]}]")
    lines.append(
        "Disable in System Settings → General → Login Items & Extensions."
    )
    return "\n".join(lines)
