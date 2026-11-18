"""
Login Items and Launch Agents inspector + safe removal.

This is one of the highest real-world performance wins on macOS.

- LaunchAgents: Simple plist files the user can safely trash.
- Login Items: Harder on modern macOS (database-backed), we do best-effort listing + guidance.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from localclean.core.executor import TrashItem


# Single source of truth for agent recommendations (CLI and dashboard).
REMOVE_PATTERNS = [
    r"cleanmymac", r"macpaw",           # CleanMyMac leftovers
    r"\.uninstaller",                   # Uninstaller running permanently
    r"adobe\.gc", r"adobe\.gco", r"adobe\.invoker",  # Adobe licence checker
]
KEEP_PATTERNS = [
    r"localclean",
    r"grammarly.*shepherd",
    r"grammarly.*updateservice",
    r"logi",
    r"figma",
    r"lmstudio",
]
# Updaters keep apps patched against security flaws. Never pre-select them.
UPDATER_PATTERN = r"update|sparkle"


def recommend_agent(label: str) -> Tuple[str, str]:
    """Return ('remove'|'keep', note)."""
    low = label.lower()
    for p in KEEP_PATTERNS:
        if re.search(p, low):
            return "keep", "Active tool — keep"
    for p in REMOVE_PATTERNS:
        if re.search(p, low):
            if re.search(r"cleanmymac|macpaw", low):
                return "remove", "CleanMyMac leftover"
            if re.search(r"\.uninstaller", low):
                return "remove", "App's uninstall watcher — safe to remove; it may come back when the app updates"
            return "remove", "Adobe licence checker (phones home)"
    # Checked after REMOVE so a leftover's updater (e.g. CleanMyMac) still goes.
    if re.search(UPDATER_PATTERN, low):
        return "keep", "Updater — keeps the app patched (keep for security)"
    return "keep", "Background service"


def bootout_user_agent(label: str) -> bool:
    """Stop a loaded user LaunchAgent now, instead of at next logout.

    Returns True if launchctl reported success. Safe to call for an agent
    that is not loaded (launchctl just fails).
    """
    try:
        r = subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}/{label}"],
            capture_output=True, text=True, timeout=8,
        )
        return r.returncode == 0
    except Exception:
        return False


def serialize_user_agents() -> list:
    out = []
    for a in list_user_launch_agents():
        rec, note = recommend_agent(a.label)
        out.append({
            "label": a.label,
            "file": a.path.name,
            "path": str(a.path),
            "loaded": a.loaded,
            "recommend": rec,
            "note": note,
        })
    return out


@dataclass
class LaunchAgent:
    path: Path
    label: str
    program: Optional[str] = None
    loaded: bool = False
    user_owned: bool = True


def list_user_launch_agents() -> List[LaunchAgent]:
    """List all user LaunchAgents (~ /Library/LaunchAgents)."""
    agents: List[LaunchAgent] = []
    agents_dir = Path.home() / "Library" / "LaunchAgents"
    if not agents_dir.exists():
        return agents

    uid = os.getuid()
    for plist_path in agents_dir.glob("*.plist"):
        try:
            with open(plist_path, "rb") as f:
                data = plistlib.load(f)
            label = data.get("Label", plist_path.stem)
            program = data.get("Program") or (data.get("ProgramArguments") or [""])[0]

            # Check if loaded (best effort)
            loaded = False
            try:
                out = subprocess.run(
                    ["launchctl", "print", f"gui/{uid}/{label}"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                loaded = out.returncode == 0
            except Exception:
                pass

            agents.append(
                LaunchAgent(
                    path=plist_path,
                    label=label,
                    program=program,
                    loaded=loaded,
                    user_owned=True,
                )
            )
        except Exception:
            continue

    return agents


def list_system_launch_agents() -> List[LaunchAgent]:
    """List system-wide LaunchAgents (read-only, we won't offer to delete)."""
    agents: List[LaunchAgent] = []
    for base in [Path("/Library/LaunchAgents"), Path("/System/Library/LaunchAgents")]:
        if not base.exists():
            continue
        for plist_path in base.glob("*.plist"):
            try:
                with open(plist_path, "rb") as f:
                    data = plistlib.load(f)
                label = data.get("Label", plist_path.stem)
                agents.append(
                    LaunchAgent(path=plist_path, label=label, user_owned=False)
                )
            except Exception:
                continue
    return agents


def build_launch_agents_trash_plan(selected_labels: Optional[List[str]] = None) -> List[TrashItem]:
    """
    Build trashable items for user launch agents.
    If selected_labels is None, returns all user agents.
    """
    agents = list_user_launch_agents()
    if selected_labels:
        agents = [a for a in agents if a.label in selected_labels or str(a.path) in selected_labels]

    items = []
    for agent in agents:
        size = agent.path.stat().st_size if agent.path.exists() else 0
        items.append(
            TrashItem(
                path=agent.path,
                size_bytes=size,
                category="launch_agent",
                reason=f"LaunchAgent: {agent.label} (loaded={agent.loaded})",
            )
        )
    return items


def try_list_login_items() -> List[str]:
    """
    Best-effort listing of Login Items on modern macOS.
    Returns list of display names / paths.
    """
    items = []
    # Method 1: sfltool (often works)
    try:
        # macOS 26 removed dump-login-items. Prefer dumpbtm; keep this
        # call so older macOS still works, then fall through.
        out = subprocess.run(
            ["sfltool", "dump-login-items"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if out.returncode == 0:
            for line in out.stdout.splitlines():
                if "Name:" in line or "URL:" in line:
                    items.append(line.strip())
    except Exception:
        pass

    # Method 2: osascript (requires permissions sometimes)
    if not items:
        try:
            script = 'tell application "System Events" to get the name of every login item'
            out = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if out.returncode == 0 and out.stdout.strip():
                items = [x.strip() for x in out.stdout.split(",") if x.strip()]
        except Exception:
            pass

    return items or ["(Could not enumerate Login Items — macOS privacy restrictions)"]


def get_agents_summary() -> str:
    """Human readable summary for CLI."""
    user_agents = list_user_launch_agents()
    system_agents = list_system_launch_agents()
    login_items = try_list_login_items()

    lines = [
        f"User LaunchAgents: {len(user_agents)}",
        f"System LaunchAgents (read-only): {len(system_agents)}",
        "",
        "Login Items (best effort):",
    ]
    for item in login_items[:12]:
        lines.append(f"  - {item}")

    if user_agents:
        lines.append("\nYour LaunchAgents (can be safely disabled by moving plist to Trash):")
        for a in user_agents[:15]:
            lines.append(f"  - {a.label}  ({a.path.name})  loaded={a.loaded}")

    return "\n".join(lines)
