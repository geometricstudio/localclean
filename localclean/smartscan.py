"""
SmartScan — one-command priority overview for localclean.

Runs all available scanners in parallel, scores each finding by
ROI (MB freed ÷ execution time × safety factor), and presents a
single ranked dashboard grouped into three priority tiers:

  P1 — Execute immediately (high value, zero risk)
  P2 — Worth doing (moderate value or minor consideration)
  P3 — System info (no action needed, just awareness)

The --execute-p1 flag runs all P1 items automatically after showing
the dashboard. Everything else stays dry-run until you choose.
"""

from __future__ import annotations

import subprocess
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Callable
from enum import Enum

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.spinner import Spinner
from rich import print as rprint

console = Console()


# ── Priority tiers ─────────────────────────────────────────────────────────

class Priority(Enum):
    P1 = 1   # High value, zero risk — execute immediately
    P2 = 2   # Worth doing — minor consideration or smaller win
    P3 = 3   # Info only — no action, just awareness


# ── Finding model ───────────────────────────────────────────────────────────

@dataclass
class Finding:
    """A single actionable or informational finding from any scanner."""
    title: str
    priority: Priority
    size_bytes: int = 0          # 0 for non-size findings
    command: str = ""            # suggested command to act on this
    note: str = ""               # short explanation
    auto_executable: bool = False # P1 items that can be executed without review
    execute_fn: Optional[Callable] = field(default=None, repr=False)  # callable for --execute-p1


# ── Size helper ─────────────────────────────────────────────────────────────

def _human_size(num_bytes: int) -> str:
    for unit in ["B", "KB", "MB", "GB"]:
        if num_bytes < 1024.0:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


def _du(path: Path) -> int:
    """Fast APFS-aware size via du -sk. Prefer scan_* in scanner.py for
    reclaimable totals so CLI `scan` and this dashboard do not invent
    two definitions of the same tile.
    """
    from localclean.core.scanner import run_du_size
    return run_du_size(path) or 0


def _smartscan_excludes() -> list:
    """Same [global_excludes] the CLI reads — no typer Context needed."""
    from localclean.core.config import resolve_config
    return list(resolve_config(None).global_excludes)


def _scan_cli_category(key: str):
    """Same ScanResult `localclean scan` would show for this category,
    including the user's configured [global_excludes].
    """
    from localclean.categories.definitions import get_category
    from localclean.core.scanner import scan_category
    cat = get_category(key)
    if not cat:
        return None
    return scan_category(cat, global_excludes=_smartscan_excludes())


# ── Individual scanners (run in parallel) ──────────────────────────────────

def _scan_health() -> List[Finding]:
    """Quick health metrics — uptime, memory (swap/compressor), load vs cores, storage."""
    findings = []

    try:
        from localclean.core.health import compute_health
        from localclean.core.machine import human_bytes
        report = compute_health()
        mem = report.memory
        storage = report.storage
        load = report.load

        for row in report.checklist:
            if row.area == "Uptime" and row.status in ("warn", "bad"):
                findings.append(Finding(
                    title=f"Uptime: {row.details}",
                    priority=Priority.P3,
                    note="Restart soon to clear accumulated swap and reset background daemons.",
                ))
            elif row.area == "Storage" and row.status == "bad":
                findings.append(Finding(
                    title=f"Storage critical: {row.details}",
                    priority=Priority.P1,
                    note="macOS needs headroom for swap and temp files.",
                    command="localclean scan",
                ))
            elif row.area == "Storage" and row.status == "warn":
                findings.append(Finding(
                    title=f"Storage low: {row.details}",
                    priority=Priority.P2,
                    note="Run a scan or large-files review.",
                    command="localclean large",
                ))
            elif row.area == "Memory" and row.status == "bad":
                findings.append(Finding(
                    title=f"Memory {mem.pressure if mem else 'CRITICAL'}: swap {human_bytes(mem.swap_used_bytes) if mem else '?'}",
                    priority=Priority.P1,
                    note="Swap/compressor are the honest 16 GB signal, not Apple's free %.",
                    command="localclean memory --relieve",
                    auto_executable=True,
                ))
            elif row.area == "Memory" and row.status == "warn":
                findings.append(Finding(
                    title=f"Memory {mem.pressure if mem else 'elevated'}",
                    priority=Priority.P2,
                    note="See which apps are costing unified memory.",
                    command="localclean memory",
                ))
            elif row.area == "Load" and row.status in ("warn", "bad"):
                findings.append(Finding(
                    title=f"Load: {row.details}",
                    priority=Priority.P3,
                    note="Compared to core count, not a raw 2.5 threshold.",
                    command="localclean memory",
                ))
    except Exception:
        pass

    # Sleep prevention
    try:
        assertions = subprocess.run(
            ["pmset", "-g", "assertions"], capture_output=True, text=True, timeout=6
        ).stdout
        count = assertions.count("PreventSystemSleep") + assertions.count("ExternalMedia")
        if count >= 3:
            findings.append(Finding(
                title=f"Sleep blocked: {count} preventers",
                priority=Priority.P3,
                note="External drives or processes preventing sleep — expected if drives connected.",
            ))
    except Exception:
        pass

    return findings


def _scan_caches() -> List[Finding]:
    """User caches and logs — same totals as `localclean scan`."""
    findings = []

    caches = _scan_cli_category("user_caches")
    if caches and caches.total_size_bytes:
        size = caches.total_size_bytes
        if size > 200 * 1024 * 1024:  # >200 MB
            findings.append(Finding(
                title="User Application Caches",
                priority=Priority.P1,
                size_bytes=size,
                note="Apps rebuild what they need. Safe to clear.",
                command="localclean clean --category user_caches --execute",
                auto_executable=True,
            ))
        elif size > 50 * 1024 * 1024:
            findings.append(Finding(
                title="User Application Caches",
                priority=Priority.P2,
                size_bytes=size,
                note="Modest size — clear if you want a fresh slate.",
                command="localclean clean --category user_caches --execute",
            ))

    logs = _scan_cli_category("user_logs")
    size = logs.total_size_bytes if logs else 0
    if size > 200 * 1024 * 1024:
        findings.append(Finding(
            title="User Logs",
            priority=Priority.P1,
            size_bytes=size,
            note="Logs older than 7 days. Newer logs are kept for debugging.",
            command="localclean clean --category user_logs --execute",
            auto_executable=True,
        ))
    elif size > 50 * 1024 * 1024:
        findings.append(Finding(
            title="User Logs",
            priority=Priority.P2,
            size_bytes=size,
            note="Older-than-7-day logs only. Live logs stay.",
            command="localclean clean --category user_logs --execute",
        ))
    elif size > 0:
        findings.append(Finding(
            title="User Logs",
            priority=Priority.P3,
            size_bytes=size,
            note="Most of Library/Logs is from the last 7 days (kept on purpose).",
        ))

    return findings


def _scan_adobe() -> List[Finding]:
    """Adobe caches — same locations as `localclean maintain --tasks adobe`."""
    findings = []
    try:
        from localclean.categories.adobe import build_adobe_trash_plan
        plan = build_adobe_trash_plan(excludes=_smartscan_excludes())
        total = sum(i.size_bytes for i in plan)
    except Exception:
        return findings
    if total > 100 * 1024 * 1024:
        findings.append(Finding(
            title="Adobe Caches",
            priority=Priority.P1,
            size_bytes=total,
            note="Media cache, previews, GPU cache. Rebuilds on next Adobe launch.",
            command="localclean maintain --tasks adobe --execute",
            auto_executable=True,
        ))
    elif total > 20 * 1024 * 1024:
        findings.append(Finding(
            title="Adobe Caches",
            priority=Priority.P2,
            size_bytes=total,
            note="Small Adobe cache — clear after heavy sessions.",
            command="localclean maintain --tasks adobe --execute",
        ))
    return findings


def _scan_downloads() -> List[Finding]:
    """Same definition as CLI `scan` category Old Downloads.

    Not the raw size of ~/Downloads. That used to be a second, larger
    number on the dashboard under a nearly identical label.
    """
    findings = []
    result = _scan_cli_category("old_downloads")
    if not result or not result.total_size_bytes:
        return findings
    total = result.total_size_bytes
    n = len(result.items)
    note = (
        f"{n} item(s) in ~/Downloads over 50 MB "
        f"(files: also skip if newer than 60 days and under 50 MB)."
    )
    findings.append(Finding(
        title="Old Downloads",
        priority=Priority.P2,
        size_bytes=total,
        note=note,
        command="localclean clean --category old_downloads",
    ))
    return findings


def _scan_ds_store() -> List[Finding]:
    """Same walk and real file sizes as `localclean scan` ds_store."""
    findings = []
    result = _scan_cli_category("ds_store")
    if not result:
        return findings
    count = len(result.items)
    if count > 100:
        findings.append(Finding(
            title=f".DS_Store files ({count:,})",
            priority=Priority.P2,
            size_bytes=result.total_size_bytes,
            note="Finder metadata. Harmless but numerous — cosmetic cleanup.",
            command="localclean clean --category ds_store --execute",
        ))
    return findings


def _scan_agents() -> List[Finding]:
    """Check for removable LaunchAgents."""
    findings = []
    try:
        from localclean.maintenance.agents import list_user_launch_agents
        import re

        REMOVE_PATTERNS = [
            r"cleanmymac", r"macpaw",
            r"\.uninstaller",
            r"adobe\.gc", r"adobe\.invoker",
            r"sparkle",
            r"updater(?!service)",
        ]
        KEEP_PATTERNS = [
            r"localclean", r"grammarly.*shepherd",
            r"grammarly.*updateservice", r"logi", r"figma", r"lmstudio",
        ]

        def _should_remove(label: str) -> bool:
            low = label.lower()
            for p in KEEP_PATTERNS:
                if re.search(p, low):
                    return False
            for p in REMOVE_PATTERNS:
                if re.search(p, low):
                    return True
            return False

        all_agents = list_user_launch_agents()
        removable = [a for a in all_agents if _should_remove(a.label)]
        if removable:
            # Build a clean readable note from agent labels
            # Use the last meaningful segment, skip empty/numeric ones
            def _short(label: str) -> str:
                parts = [p for p in label.split(".") if p and not p.isdigit()]
                return parts[-1] if parts else label

            names = [_short(a.label) for a in removable[:3]]
            names = [n for n in names if n]  # drop any blanks
            note = ", ".join(names) + (" +more" if len(removable) > 3 else "")

            findings.append(Finding(
                title=f"{len(removable)} removable agent(s)",
                priority=Priority.P2,
                note=note,
                command="localclean agents --execute",
            ))
    except Exception:
        pass
    return findings


def _scan_languages(quiet: bool = False) -> List[Finding]:
    """Unused .lproj language folders."""
    findings = []
    try:
        from localclean.categories.language_files import scan_language_files
        result = scan_language_files(quiet=quiet, excludes=_smartscan_excludes())
        if result.total_size > 10 * 1024 * 1024:
            findings.append(Finding(
                title=f"Unused language files ({result.app_count} apps)",
                priority=Priority.P2,
                size_bytes=result.total_size,
                note=f"{result.language_count} languages removable across {result.app_count} apps.",
                command="localclean languages --execute",
            ))
        elif result.total_size > 0:
            findings.append(Finding(
                title=f"Unused language files",
                priority=Priority.P2,
                size_bytes=result.total_size,
                note="Minor — only a few apps have accessible language folders.",
                command="localclean languages --execute",
            ))
    except Exception:
        pass
    return findings


def _scan_dev_tools() -> List[Finding]:
    """Dev tool caches: Homebrew, npm, pip, Cursor, LM Studio."""
    findings = []
    try:
        from localclean.categories.dev_tools import scan_dev_tools
        result = scan_dev_tools(excludes=_smartscan_excludes())

        # Clearable caches
        if result.total_clearable > 20 * 1024 * 1024:  # >20 MB
            findings.append(Finding(
                title=f"Dev tool caches ({len(result.targets)} tools)",
                priority=Priority.P2,
                size_bytes=result.total_clearable,
                note="Homebrew, npm, pip, Cursor — all safe to clear.",
                command="localclean devclean --execute",
            ))
        elif result.total_clearable > 0:
            findings.append(Finding(
                title="Dev tool caches",
                priority=Priority.P2,
                size_bytes=result.total_clearable,
                note="Minor accumulation across dev tools.",
                command="localclean devclean --execute",
            ))

        # LM Studio models — always surface if present, info only
        if result.lm_studio_total > 1 * 1024 * 1024 * 1024:  # >1 GB
            findings.append(Finding(
                title=f"LM Studio models ({len(result.lm_studio_models)} installed)",
                priority=Priority.P3,
                size_bytes=result.lm_studio_total,
                note="Review unused models in LM Studio → My Models. Never auto-deleted.",
                command="localclean devclean",
            ))
    except Exception:
        pass
    return findings


def _scan_trash() -> List[Finding]:
    """Same total as CLI `scan` Trash Bins (~/.Trash plus volume trashes)."""
    findings = []
    result = _scan_cli_category("trash")
    if not result:
        return findings
    size = result.total_size_bytes
    if size > 500 * 1024 * 1024:
        findings.append(Finding(
            title="Trash Bins",
            priority=Priority.P1,
            size_bytes=size,
            note="User Trash plus trashes on mounted volumes. Empty in Finder to reclaim.",
            command="Empty Trash in Finder (right-click → Empty Trash)",
        ))
    elif size > 100 * 1024 * 1024:
        findings.append(Finding(
            title="Trash Bins",
            priority=Priority.P2,
            size_bytes=size,
            note="User Trash plus trashes on mounted volumes.",
            command="Empty Trash in Finder",
        ))
    return findings


def _scan_timemachine_snapshots() -> List[Finding]:
    """Local Time Machine snapshots on the Data APFS volume.

    These are APFS copy-on-write snapshots created by Time Machine before
    each backup. They are:
    - All marked Purgeable=Yes by macOS (safe to delete)
    - Deletable via: tmutil deletelocalsnapshots <date>
    - Distinct from the external TM backup itself (which stays untouched)
    """
    findings = []
    try:
        result = subprocess.run(
            ["tmutil", "listlocalsnapshots", "/"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            return findings

        snapshots = [
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip().startswith("com.apple.TimeMachine.")
        ]

        if not snapshots:
            return findings

        # Build delete command — deletes all local snapshots at once
        # Each snapshot name is like: com.apple.TimeMachine.2026-06-11-011208.local
        # tmutil deletelocalsnapshots takes the date portion: 2026-06-11-011208
        dates = []
        for snap in snapshots:
            # Extract date: com.apple.TimeMachine.YYYY-MM-DD-HHMMSS.local
            parts = snap.replace(".local", "").split(".")
            if len(parts) >= 3:
                dates.append(parts[-1])  # e.g. 2026-06-11-011208

        count = len(snapshots)
        # Size is hard to measure precisely (APFS CoW), so we report count only.
        # A conservative estimate: each snapshot ~200MB-2GB depending on changes.
        # We surface as P2 (not P1) since external backup needed before deleting.
        findings.append(Finding(
            title=f"Time Machine local snapshots ({count} on SSD)",
            priority=Priority.P2,
            size_bytes=0,   # unknown until deleted; APFS reports freed space after
            note=(
                f"{count} purgeable snapshot(s) on internal SSD. "
                "Safe to delete if you have an external backup."
            ),
            command="localclean snapshots --execute",
        ))

    except Exception:
        pass
    return findings




def _scan_large_files() -> List[Finding]:
    """Large/old files in user folders (not external volumes)."""
    findings = []
    try:
        from localclean.categories.large_files import scan_large_files
        result = scan_large_files(
            min_size_mb=100, min_age_days=30, include_volumes=False, max_hits=20,
            excludes=_smartscan_excludes(),
        )
        if result.total_bytes > 500 * 1024 * 1024:
            findings.append(Finding(
                title=f"Large/old files ({len(result.hits)} items)",
                priority=Priority.P2,
                size_bytes=result.total_bytes,
                note="Downloads/Desktop/Documents. External disks skipped.",
                command="localclean large",
            ))
    except Exception:
        pass
    return findings


def _scan_privacy() -> List[Finding]:
    findings = []
    try:
        from localclean.categories.privacy import collect_privacy_targets
        from localclean.core.scanner import _matches_exclude
        ex = _smartscan_excludes()
        safe = [t for t in collect_privacy_targets(include_browsers=False) if t.group == "safe"]
        total = sum(
            t.size_bytes for t in safe
            if not t.paths or not all(_matches_exclude(p, ex) for p in t.paths)
        )
        if total > 5 * 1024 * 1024:
            findings.append(Finding(
                title="Privacy sweep (safe group)",
                priority=Priority.P2,
                size_bytes=total,
                note="Recents, saved windows, Quick Look thumbs. Not browser logouts.",
                command="localclean privacy --execute",
            ))
    except Exception:
        pass
    return findings


def _scan_protect() -> List[Finding]:
    findings = []
    try:
        from localclean.protect import scan_threats
        report = scan_threats()
        n = len(report.trashable)
        if n:
            size = sum(h.size_bytes for h in report.trashable)
            findings.append(Finding(
                title=f"{n} known leftover(s) (local threat list)",
                priority=Priority.P2,
                size_bytes=size,
                note="PUA/adware leftovers from a local list. Not a cloud antivirus.",
                command="localclean protect --execute",
            ))
    except Exception:
        pass
    return findings


def _scan_hidden_space() -> List[Finding]:
    findings = []
    try:
        from localclean.categories.space import hidden_space_targets
        for f in hidden_space_targets():
            if f.size_bytes < 50 * 1024 * 1024:
                continue
            findings.append(Finding(
                title=f.label,
                priority=Priority.P2,
                size_bytes=f.size_bytes,
                note=f.note,
                command="localclean space",
            ))
    except Exception:
        pass
    return findings


SCANNERS = [
    ("Health", _scan_health),
    ("Caches & Logs", _scan_caches),
    ("Adobe", _scan_adobe),
    ("Downloads", _scan_downloads),
    ("Large files", _scan_large_files),
    ("DS_Store", _scan_ds_store),
    ("Agents", _scan_agents),
    ("Languages", _scan_languages),
    ("Dev Tools", _scan_dev_tools),
    ("Trash", _scan_trash),
    ("TM Snapshots", _scan_timemachine_snapshots),
    ("Privacy", _scan_privacy),
    ("Protect", _scan_protect),
    ("Hidden space", _scan_hidden_space),
]


def run_smartscan(verbose: bool = False, quiet: bool = False) -> List[Finding]:
    """
    Run all scanners in parallel and return findings sorted by priority + size.

    quiet=True suppresses all Rich output (used by dashboard/GUI context).
    """
    all_findings: List[Finding] = []

    # Build scanner list, passing quiet flag to scanners that support it
    scanners = [
        (name, (lambda q=quiet: _scan_languages(quiet=q)) if name == "Languages" else fn)
        for name, fn in SCANNERS
    ]

    def _run_scanners():
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = {
                executor.submit(scanner_fn): name
                for name, scanner_fn in scanners
            }
            for future in as_completed(futures):
                name = futures[future]
                try:
                    results = future.result(timeout=30)
                    all_findings.extend(results)
                    if verbose and not quiet:
                        rprint(f"[dim]  ✓ {name}: {len(results)} finding(s)[/]")
                except Exception as e:
                    if verbose and not quiet:
                        rprint(f"[yellow]  ✗ {name}: {e}[/]")

    if quiet:
        _run_scanners()
    else:
        with console.status("[bold cyan]SmartScan running all checks in parallel...[/]", spinner="dots"):
            _run_scanners()

    # Sort: P1 first, then by size descending
    all_findings.sort(key=lambda f: (f.priority.value, -f.size_bytes))
    return all_findings


# ── Display ─────────────────────────────────────────────────────────────────

def display_smartscan(findings: List[Finding]) -> None:
    """Render the priority-grouped SmartScan dashboard."""

    p1 = [f for f in findings if f.priority == Priority.P1]
    p2 = [f for f in findings if f.priority == Priority.P2]
    p3 = [f for f in findings if f.priority == Priority.P3]

    p1_total = sum(f.size_bytes for f in p1)
    p2_total = sum(f.size_bytes for f in p2)

    # ── P1 ──
    if p1:
        table = Table(
            title=f"[bold red]PRIORITY 1[/] — Act now  ·  {_human_size(p1_total)} recoverable",
            show_lines=False,
            expand=True,
            border_style="red",
        )
        table.add_column("Finding", style="bold")
        table.add_column("Size", justify="right", style="green")
        table.add_column("Command", style="cyan dim")
        table.add_column("Note", style="dim")

        for f in p1:
            table.add_row(
                f.title,
                _human_size(f.size_bytes) if f.size_bytes else "—",
                f.command,
                f.note,
            )
        console.print(table)
        console.print()

    # ── P2 ──
    if p2:
        table = Table(
            title=f"[bold yellow]PRIORITY 2[/] — Worth doing  ·  {_human_size(p2_total)} available",
            show_lines=False,
            expand=True,
            border_style="yellow",
        )
        table.add_column("Finding", style="bold")
        table.add_column("Size", justify="right", style="green")
        table.add_column("Command", style="cyan dim")
        table.add_column("Note", style="dim")

        for f in p2:
            table.add_row(
                f.title,
                _human_size(f.size_bytes) if f.size_bytes else "—",
                f.command,
                f.note,
            )
        console.print(table)
        console.print()

    # ── P3 ──
    if p3:
        table = Table(
            title="[bold dim]PRIORITY 3[/] — System info (no action needed)",
            show_lines=False,
            expand=True,
            border_style="dim",
        )
        table.add_column("Finding")
        table.add_column("Note", style="dim")
        table.add_column("Command", style="dim")

        for f in p3:
            table.add_row(f.title, f.note, f.command)
        console.print(table)
        console.print()

    # ── Summary line ──
    total = p1_total + p2_total
    if total:
        rprint(f"[bold]Total recoverable:[/] [green]{_human_size(total)}[/]  "
               f"[dim]({_human_size(p1_total)} immediately, {_human_size(p2_total)} with review)[/]")
    else:
        rprint("[green]Your Mac is clean. Nothing significant to reclaim right now.[/]")

    if not findings:
        rprint("[green]All systems healthy — no findings.[/]")


# ── Auto-execute P1 ─────────────────────────────────────────────────────────

def execute_p1(findings: List[Finding]) -> None:
    """Execute all P1 auto-executable findings via their CLI commands."""
    p1_auto = [f for f in findings if f.priority == Priority.P1 and f.auto_executable and f.command]

    if not p1_auto:
        rprint("[yellow]No auto-executable P1 findings.[/]")
        return

    rprint(f"\n[bold red]Executing {len(p1_auto)} Priority 1 items...[/]\n")

    for f in p1_auto:
        rprint(f"[bold]→ {f.title}[/]  [dim]{f.command}[/]")
        try:
            # Run the localclean command as a subprocess
            cmd_parts = f.command.split()
            # Replace 'localclean' with the venv python path for reliability
            import sys
            venv_python = sys.executable
            script = str(Path(__file__).parent.parent / "localclean.py")
            full_cmd = [venv_python, script] + cmd_parts[1:]  # strip 'localclean'
            result = subprocess.run(full_cmd, timeout=120)
            if result.returncode == 0:
                rprint(f"  [green]✓ Done[/]")
            else:
                rprint(f"  [yellow]⚠ Completed with warnings[/]")
        except Exception as e:
            rprint(f"  [red]✗ Failed: {e}[/]")
        rprint()


# ── Dashboard data feed ────────────────────────────────────────────────────
#
# Everything the dashboard window shows comes from one JSON document,
# produced by `localclean smartscan --json`. Each section below is collected
# on its own: if one fails (a missing permission, an app that isn't
# installed), that section is left empty and the rest still arrive.

def _dash_lm_models() -> list:
    from localclean.categories.dev_tools import scan_dev_tools
    dev_result = scan_dev_tools(quiet=True)
    return [{"name": n, "size": s} for n, s in dev_result.lm_studio_models]


def _dash_health() -> dict:
    from localclean.core.health import compute_health
    return {"score": compute_health().score}


def _dash_agents() -> list:
    from localclean.maintenance.agents import serialize_user_agents
    return serialize_user_agents()


def _dash_apps() -> list:
    from localclean.uninstaller import list_installed_apps
    return list_installed_apps()


def _dash_history() -> list:
    from localclean.core.history import read_history
    return read_history(12)


def _dash_privacy() -> list:
    from localclean.categories.privacy import collect_privacy_targets
    return [
        {
            "key": t.key,
            "label": t.label,
            "group": t.group,
            "size_bytes": t.size_bytes,
            "note": t.note,
        }
        for t in collect_privacy_targets(include_browsers=True)
    ]


def _dash_protect() -> list:
    from localclean.protect import scan_threats
    return [
        {
            "title": h.title,
            "kind": h.kind,
            "size_bytes": h.size_bytes,
            "note": h.note,
            "trashable": h.trashable,
            "needs_admin": h.needs_admin,
            "path": str(h.path) if h.path else "",
        }
        for h in scan_threats().hits
    ]


def _dash_space_hidden() -> list:
    from localclean.categories.space import hidden_space_targets
    return [
        {
            "label": f.label,
            "size_bytes": f.size_bytes,
            "note": f.note,
            "key": f.key,
        }
        for f in hidden_space_targets()
    ]


def _dash_large_files() -> list:
    from localclean.categories.large_files import scan_large_files
    lr = scan_large_files(
        min_size_mb=100, min_age_days=30,
        include_volumes=False, max_hits=40,
    )
    return [
        {
            "path": str(h.path),
            "size_bytes": h.size_bytes,
            "age_days": h.age_days,
        }
        for h in lr.hits
    ]


def _section(collect: Callable, empty):
    """Run one collector; a failure leaves that section empty instead of breaking the feed."""
    try:
        return collect()
    except Exception:
        return empty


def build_dashboard_payload() -> dict:
    """The dashboard's whole data feed, as a dict ready for json.dumps.

    Nothing is printed to stdout while collecting (Rich output is sent to
    stderr instead), so the CLI can print the JSON and nothing else.
    """
    import contextlib
    import sys

    with contextlib.redirect_stdout(sys.stderr):
        findings = run_smartscan(quiet=True)
        lm_models = _section(_dash_lm_models, [])
        health = _section(_dash_health, {"score": 0})
        agents = _section(_dash_agents, [])
        apps = _section(_dash_apps, [])
        history = _section(_dash_history, [])  # after health, which records today's score
        privacy = _section(_dash_privacy, [])
        protect = _section(_dash_protect, [])
        space_hidden = _section(_dash_space_hidden, [])
        large_files = _section(_dash_large_files, [])

    return {
        "findings": [
            {
                "title": f.title,
                "priority": f.priority.value,
                "size_bytes": f.size_bytes,
                "command": f.command,
                "note": f.note,
                "auto_executable": f.auto_executable,
            }
            for f in findings
            # LM Studio models get their own section (lm_models).
            if "lm studio" not in f.title.lower()
        ],
        "health": health,
        "lm_models": lm_models,
        "agents": agents,
        "apps": apps,
        "large_files": large_files,
        "history": history,
        "privacy": privacy,
        "protect": protect,
        "space_hidden": space_hidden,
    }
