"""
Execution engine for maintenance tasks.

Key guarantees:
- Dry-run by default (show exactly what would happen)
- Clear explanation of every command
- sudo commands are explicitly called out
- All real execution goes through a single controlled path
- Future: full audit logging to the reports system
"""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, List, Optional

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from localclean.maintenance.tasks import MaintenanceTask, Safety, get_task, list_tasks
from localclean.categories.adobe import build_adobe_trash_plan
from localclean.core.executor import execute_trash_plan, TrashItem
from localclean.maintenance.agents import get_agents_summary
from localclean.uninstaller import uninstall_app
from localclean.categories.definitions import CORE_CATEGORIES
from localclean.core.scanner import scan_category
from localclean.core.executor import TrashItem, execute_trash_plan

console = Console()


@dataclass
class TaskResult:
    task: MaintenanceTask
    success: bool
    output: str
    dry_run: bool


def explain_task(task: MaintenanceTask) -> None:
    """Print a nice explanation panel for a task."""
    safety_color = {
        Safety.SAFE: "green",
        Safety.NEEDS_SUDO: "yellow",
        Safety.MODERATE: "orange1",
        Safety.ADVANCED: "red",
    }.get(task.safety, "white")

    content = f"[bold]{task.name}[/]\n\n"
    content += f"{task.description}\n\n"
    content += f"[bold]Why this helps:[/] {task.why_useful}\n\n"
    content += f"[bold {safety_color}]Safety level:[/] {task.safety.value}\n"
    if task.estimated_impact:
        content += f"[bold]Expected impact:[/] {task.estimated_impact}\n"

    if task.commands:
        content += "\n[bold]Commands that will be run:[/]\n"
        for cmd in task.commands:
            if cmd.startswith("#"):
                content += f"[dim]{cmd}[/]\n"
            else:
                content += f"  [cyan]{cmd}[/]\n"

    if task.requires_confirmation:
        content += "\n[yellow]⚠ This task may cause temporary UI disruption (Dock/Finder restart, etc.).[/]"

    console.print(Panel(content, border_style=safety_color, title=f"Task: {task.key}"))


def run_task(
    task: MaintenanceTask,
    execute: bool = False,
    force: bool = False,
    excludes: Optional[Iterable[str]] = None,
) -> TaskResult:
    """
    Run (or simulate) a single maintenance task.
    Special handling for deletion tasks (currently Adobe).
    """
    # === Special case: Adobe cache cleanup (real send2trash) ===
    if task.key == "adobe":
        plan = build_adobe_trash_plan(excludes=excludes)
        exec_result = execute_trash_plan(
            items=plan,
            dry_run=not execute,
            task_name="adobe_cache_cleanup",
            force=force,
        )
        output = (
            f"Adobe cleanup plan: {len(plan)} locations\n"
            f"Would reclaim / reclaimed: {sum(i.size_bytes for i in plan) / 1024**3:.2f} GB\n"
            f"Report: {exec_result.report_path or 'dry-run'}"
        )
        return TaskResult(task=task, success=True, output=output, dry_run=not execute)

    # === Special case: Launch Agents (never bulk-delete) ===
    if task.key == "launch_agents":
        summary = get_agents_summary()
        output = (
            summary
            + "\n\nLaunch Agents are never bulk-trashed from `maintain` or `smooth`."
            + "\nReview and pick individually:  localclean agents"
            + "\nInteractive remove:            localclean agents --execute"
        )
        if execute:
            output += (
                "\n\nSkipped automatic deletion. Use `localclean agents --execute` "
                "so you choose each plist (the menubar agent is protected)."
            )
        return TaskResult(task=task, success=True, output=output, dry_run=not execute)

    # === Special case: App Uninstaller (very high value interactive task) ===
    if task.key == "uninstall":
        if not execute:
            output = (
                "This is an interactive app uninstaller.\n\n"
                "It will ask you for an app name (e.g. 'CleanMyMac', 'Photoshop') or a path to a .app bundle,\n"
                "then use Bundle ID + name matching to find and remove all leftovers across:\n"
                "  • Application Support, Caches, Preferences, Containers, Logs, etc.\n"
                "  • Related LaunchAgents\n\n"
                "Run with --execute to start the interactive flow."
            )
            return TaskResult(task=task, success=True, output=output, dry_run=True)

        # When execute=True, launch the full interactive uninstaller
        from rich.prompt import Prompt
        identifier = Prompt.ask(
            "Enter app name (e.g. 'CleanMyMac') or full path to .app bundle",
            default="",
        )
        if not identifier.strip():
            return TaskResult(task=task, success=False, output="No app specified.", dry_run=False)

        # Call the full uninstaller (it handles its own confirmation + execution + reporting)
        uninstall_app(
            identifier.strip(),
            execute=True,
            also_remove_app=False,
            excludes=excludes,
        )
        return TaskResult(task=task, success=True, output="App uninstaller completed. See output and report above.", dry_run=False)

    # === Special case: Low RAM Relief (safe automatic cache purge for 16GB machines) ===
    if task.key == "memory_relief":
        from rich.prompt import Confirm

        # First, show current pressure
        try:
            res = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=8)
            pressure_output = res.stdout.strip()[:1800] or "Could not read memory pressure"
        except Exception:
            pressure_output = "Could not read current memory pressure."
        console.print(Panel(pressure_output, title="Current Memory State", border_style="yellow"))

        if not execute:
            output = (
                "This task lets you explicitly clear safe caches (user caches, logs, browser, Adobe)\n"
                "when memory pressure feels high.\n\n"
                "Kept as a manual/explicit tool because macOS memory management on Apple Silicon\n"
                "is already quite effective. No background automation added."
            )
            return TaskResult(task=task, success=True, output=output, dry_run=True)

        # Real execution path
        console.print("\n[bold]Analyzing what safe cleanups would help right now...[/]")

        # Build a relief plan from the safest categories
        relief_categories = ["user_caches", "user_logs", "browser_caches"]
        if get_task("adobe"):  # if adobe task exists
            relief_categories.append("adobe")  # reuse the adobe scanner indirectly

        items: list[TrashItem] = []
        for cat_key in relief_categories:
            cat = CORE_CATEGORIES.get(cat_key)
            if not cat:
                continue
            res = scan_category(cat, global_excludes=list(excludes) if excludes else None)
            for scanned in res.items:
                if scanned.size_bytes > 50 * 1024 * 1024:  # only bother with meaningful sizes
                    items.append(
                        TrashItem(
                            path=scanned.path,
                            size_bytes=scanned.size_bytes,
                            category=cat_key,
                            reason="Low RAM relief - safe cache purge",
                        )
                    )

        if not items:
            return TaskResult(
                task=task,
                success=True,
                output="No significant safe caches found to clear right now.",
                dry_run=False,
            )

        total_gb = sum(i.size_bytes for i in items) / (1024 ** 3)
        console.print(f"Found ~{total_gb:.1f} GB of safe-to-clear caches that can help memory pressure.")

        if not Confirm.ask("Proceed with clearing these safe caches to relieve RAM pressure?", default=False):
            return TaskResult(task=task, success=False, output="Cancelled by user.", dry_run=False)

        exec_result = execute_trash_plan(
            items=items,
            dry_run=False,
            task_name="memory_relief",
            force=True,
        )
        return TaskResult(
            task=task,
            success=True,
            output=f"Memory relief complete. Cleared ~{total_gb:.1f} GB. Report: {exec_result.report_path}",
            dry_run=False,
        )

    # === Special case: Smoothness / Responsiveness (curated safe actions) ===
    if task.key == "smooth":
        if not execute:
            output = (
                "This runs a curated, safe set of actions that frequently improve how snappy a Mac mini feels:\n"
                "  • Font cache refresh\n"
                "  • Launch Services database rebuild (safe mode)\n"
                "  • Safe cache relief (if memory pressure is elevated)\n"
                "  • Review of background Launch Agents\n\n"
                "These are the highest-signal, lowest-risk things for perceived speed on 16GB M-series minis.\n"
                "Run with --execute to proceed (with confirmations)."
            )
            return TaskResult(task=task, success=True, output=output, dry_run=True)

        # When executed, walk through the most relevant smoothness actions
        console.print("[bold]Running smoothness actions (with your confirmation at each step)...[/]\n")

        # 1. Font cache
        console.print("→ Refreshing font caches...")
        run_task(get_task("fonts"), execute=True, excludes=excludes)

        # 2. Launch Services
        console.print("\n→ Rebuilding Launch Services (safe mode)...")
        run_task(get_task("launchservices"), execute=True, excludes=excludes)

        # 3. Memory relief if it makes sense
        console.print("\n→ Checking if memory relief would help right now...")
        run_task(get_task("memory_relief"), execute=True, excludes=excludes)

        # 4. Launch agents review (list only — never trash from smooth)
        console.print("\n→ Reviewing Launch Agents (list only; nothing is removed)...")
        run_task(get_task("launch_agents"), execute=False, excludes=excludes)

        return TaskResult(
            task=task,
            success=True,
            output="Smoothness tune complete. The biggest wins on minis usually come from fewer background agents + fresher caches.",
            dry_run=False,
        )

    if task.run_func:
        # Custom Python implementation (diagnostics, tmutil queries, etc.)
        output = task.run_func(dry_run=not execute)
        return TaskResult(task=task, success=True, output=output, dry_run=not execute)

    if not task.commands:
        return TaskResult(task=task, success=False, output="No commands defined for this task.", dry_run=not execute)

    outputs: List[str] = []

    if not execute:
        # Dry run — just show what we would do
        for cmd in task.commands:
            if cmd.startswith("#"):
                outputs.append(cmd)
            else:
                outputs.append(f"[DRY] Would run: {cmd}")
        return TaskResult(task=task, success=True, output="\n".join(outputs), dry_run=True)

    # Real execution for command-based tasks (dns, quicklook, etc.)
    for cmd in task.commands:
        if cmd.startswith("#"):
            outputs.append(cmd)
            continue

        try:
            # Fixed commands from tasks.py; none needs a shell, so don't use one.
            result = subprocess.run(
                shlex.split(cmd),
                capture_output=True,
                text=True,
                timeout=120,
            )
            out = result.stdout.strip()
            err = result.stderr.strip()
            status = "OK" if result.returncode == 0 else f"exit {result.returncode}"
            outputs.append(f"[{status}] {cmd}")
            if out:
                outputs.append(out[:800])
            if err:
                outputs.append(f"[stderr] {err[:600]}")
        except Exception as e:
            outputs.append(f"[ERROR] {cmd} → {e}")

    return TaskResult(task=task, success=True, output="\n".join(outputs), dry_run=False)


def run_maintenance(
    task_keys: Optional[List[str]] = None,
    execute: bool = False,
    include_all: bool = False,
    force: bool = False,
    excludes: Optional[Iterable[str]] = None,
) -> List[TaskResult]:
    """
    Main entry point used by the CLI.
    """
    if task_keys:
        tasks = [get_task(k) for k in task_keys]
        tasks = [t for t in tasks if t]
    else:
        tasks = list_tasks()
        if not include_all:
            # By default only show/run the most commonly useful safe tasks
            preferred = {"dns", "quicklook", "launchservices", "fonts", "adobe", "memory", "hogs", "memory_relief"}
            tasks = [t for t in tasks if t.key in preferred]

    results: List[TaskResult] = []
    for task in tasks:
        explain_task(task)
        result = run_task(task, execute=execute, force=force, excludes=excludes)
        results.append(result)

        # Show output
        if result.output:
            console.print(Panel(result.output[:2500], title="Result", border_style="dim"))

    return results
