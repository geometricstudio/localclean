"""System commands: maintenance, smoothness, memory, startup items, apps, space."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import print as rprint
from rich.progress import track

from localclean import __version__
from localclean.categories.definitions import (
    CORE_CATEGORIES,
    DEV_CATEGORIES,
    RiskLevel,
    get_category,
)
from localclean.core.config import AppConfig, resolve_config
from localclean.core.scanner import ScanResult, scan_category, human_size, _matches_exclude
from localclean.core.executor import TrashItem, execute_trash_plan, human_size as exec_human_size
from localclean.core.machine import human_bytes, macos_major, profile_label
from localclean.maintenance.runner import run_maintenance
from localclean.maintenance.tasks import list_tasks, Safety

from localclean.cli._common import _app_config, console


def maintain(
    ctx: typer.Context,
    tasks: Optional[str] = typer.Option(
        None,
        "--tasks",
        "-t",
        help="Comma-separated task keys (..., memory_relief, smooth, launch_agents, uninstall, ...). 'smooth' is a curated set for perceived responsiveness on Mac minis.",
    ),
    execute: bool = typer.Option(
        False,
        "--execute",
        "-x",
        help="Actually run the maintenance tasks. Without this, shows exactly what would happen (dry-run).",
    ),
    all: bool = typer.Option(
        False, "--all", help="Include every available maintenance task (including more advanced ones)."
    ),
    list_tasks_flag: bool = typer.Option(
        False, "--list", "-l", help="Just list available tasks with descriptions and exit."
    ),
    force: bool = typer.Option(
        False, "--force", help="Skip confirmation prompts (for GUI/scripted use). Requires --execute."
    ),
):
    """
    Run safe system maintenance and performance tasks.

    These are the "tune-up" actions that go beyond simple junk deletion:
    DNS, Launch Services, Quick Look, font caches, Adobe-specific cleanup, memory diagnostics, etc.

    [bold green]Always starts in dry-run mode[/]. Add --execute when you're ready.

    Examples:
        localclean maintain
        localclean maintain --tasks dns,quicklook
        localclean maintain --tasks adobe --execute
    """
    if list_tasks_flag:
        table = Table(title="Available Maintenance Tasks", show_lines=True)
        table.add_column("Key", style="cyan")
        table.add_column("Name", style="bold")
        table.add_column("Safety")
        table.add_column("Description", style="dim")

        for t in list_tasks():
            safety_style = {
                Safety.SAFE: "green",
                Safety.NEEDS_SUDO: "yellow",
                Safety.MODERATE: "orange1",
                Safety.ADVANCED: "red",
            }.get(t.safety, "white")

            table.add_row(
                t.key,
                t.name,
                f"[{safety_style}]{t.safety.value}[/]",
                t.description[:70] + ("..." if len(t.description) > 70 else ""),
            )
        console.print(table)
        rprint("\n[dim]Use --tasks key1,key2 or run without args for the recommended safe set.[/]")
        return

    task_list = [x.strip() for x in tasks.split(",")] if tasks else None

    console.print(
        Panel.fit(
            "[bold blue]localclean maintain[/] — Safe performance & system maintenance\n"
            f"Mode: {'[red]EXECUTE[/]' if execute else '[green]DRY RUN[/]'}",
            border_style="blue",
        )
    )

    run_maintenance(
        task_keys=task_list,
        execute=execute,
        include_all=all,
        force=force,
        excludes=_app_config(ctx).global_excludes,
    )


def smooth(ctx: typer.Context, execute: bool = typer.Option(False, "--execute", "-x")):
    """
    Curated actions to improve perceived speed and smoothness on a Mac mini.

    Focuses on the highest-impact, lowest-risk things:
    - Font caches
    - Launch Services
    - Safe cache relief when memory pressure is high
    - Review of background Launch Agents

    This is deliberately conservative. macOS is already quite good at performance.
    """
    from localclean.maintenance.runner import run_maintenance

    run_maintenance(
        task_keys=["smooth"],
        execute=execute,
        excludes=_app_config(ctx).global_excludes,
    )


def memory(
    ctx: typer.Context,
    relieve: bool = typer.Option(
        False, "--relieve", "-r",
        help="Preview (or with --execute, run) a safe low-RAM cache purge.",
    ),
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Actually run the cache purge. Requires --relieve. Dry-run otherwise.",
    ),
    watch: bool = typer.Option(
        False, "--watch",
        help="Show current memory state with recommendations for 16GB machines.",
    ),
):
    """
    RAM advisor for 16 GB M-series Macs (M2 Pro Mini).

    Scores swap + compressor (not Apple's misleading free %). Groups Chrome
    helpers, Adobe, Figma, LM Studio, Citrix into a cost-of-keeping-open list.
    """
    from localclean.core.machine import detect_machine, human_bytes, read_memory
    from localclean.maintenance.ram import collect_app_ram
    from localclean.maintenance.runner import run_maintenance

    profile = detect_machine()
    snap = read_memory()
    color = {
        "NORMAL": "green", "MODERATE": "yellow",
        "HIGH": "orange1", "CRITICAL": "red",
    }.get(snap.pressure, "white")

    console.print(Panel.fit(
        f"[bold]localclean memory[/] — {profile_label(profile)}\n"
        f"Pressure: [{color}]{snap.pressure}[/]  ·  "
        f"swap {human_bytes(snap.swap_used_bytes)} / {human_bytes(snap.swap_total_bytes)}  ·  "
        f"compressor {human_bytes(snap.compressor_occupied_bytes)}"
        + (f"  ·  Apple free {snap.apple_free_pct}%" if snap.apple_free_pct is not None else ""),
        border_style=color,
    ))

    apps = collect_app_ram()
    if apps:
        table = Table(title="What's using unified memory", show_lines=False, expand=True)
        table.add_column("App", style="cyan")
        table.add_column("RAM", justify="right", style="yellow")
        table.add_column("Procs", justify="right")
        table.add_column("Advice", style="dim")
        for a in apps:
            table.add_row(a.label, human_bytes(a.rss_bytes), str(a.pids), a.hint)
        console.print(table)

    for line in snap.advice:
        rprint(f"  {line}")

    if relieve:
        rprint("")
        run_maintenance(
            task_keys=["memory_relief"],
            execute=execute,
            excludes=_app_config(ctx).global_excludes,
        )
        return

    if watch:
        rprint("\n[dim]Tip: localclean memory --relieve   then   --relieve --execute[/]")


def space(ctx: typer.Context):
    """Folder size map of home + Mail downloads + iOS backups (read-only)."""
    from localclean.categories.space import hidden_space_targets, home_space_map
    from localclean.core.machine import human_bytes

    console.print(Panel.fit("[bold cyan]localclean space[/] — Where disk is going", border_style="cyan"))
    table = Table(title="Home & Library", show_lines=False, expand=True)
    table.add_column("Folder", style="cyan")
    table.add_column("Size", justify="right", style="yellow")
    table.add_column("Note", style="dim")
    for f in home_space_map()[:18]:
        table.add_row(f.label, human_bytes(f.size_bytes), f.note)
    console.print(table)

    hidden = hidden_space_targets()
    if hidden:
        t2 = Table(title="Hidden but large", show_lines=True, expand=True)
        t2.add_column("Item", style="cyan")
        t2.add_column("Size", justify="right", style="yellow")
        t2.add_column("Note", style="dim")
        for f in hidden:
            t2.add_row(f.label, human_bytes(f.size_bytes), f.note)
        console.print(t2)
        rprint("[dim]Mail downloads: localclean privacy  does not touch mailboxes. "
               "iOS backups: delete old devices in Finder, or ask before trashing.[/]")


def agents(
    ctx: typer.Context,
    execute: bool = typer.Option(False, "--execute", "-x", help="Interactively select and remove LaunchAgent plists."),
    btm: bool = typer.Option(
        False, "--btm",
        help="Also list Background Items via sfltool dumpbtm.",
    ),
):
    """
    Inspect and selectively remove Login Items + Launch Agents.

    Lists all your user LaunchAgents with smart recommendations.
    In --execute mode you pick exactly which ones to remove — never all-or-nothing.
    All removals go to Trash (recoverable).

    Examples:
        localclean agents              # List + recommendations (safe)
        localclean agents --btm        # Also dump Background Items (sfltool dumpbtm)
        localclean agents --execute    # Interactive selection, then remove chosen ones
    """
    from localclean.maintenance.agents import list_user_launch_agents, build_launch_agents_trash_plan, try_list_login_items
    from localclean.core.executor import execute_trash_plan
    from rich.prompt import Prompt

    # ── Recommendations (shared with the dashboard) ────────────────────────
    from localclean.maintenance.agents import recommend_agent, bootout_user_agent

    def _should_remove(label: str) -> bool:
        return recommend_agent(label)[0] == "remove"

    def _removal_note(label: str) -> str:
        return f"[dim]{recommend_agent(label)[1]}[/]"

    # ── Header ─────────────────────────────────────────────────────────────
    console.print(Panel.fit(
        "[bold magenta]localclean agents[/] — Launch Agents & Login Items\n"
        "[dim]Smart recommendations pre-selected. You choose what actually gets removed.[/]",
        border_style="magenta",
    ))

    # ── Background Items (opt-in: sfltool dumpbtm)
    if btm:
        try:
            from localclean.maintenance.btm import read_btm, updater_label
            report = read_btm()
            if report.error:
                rprint(f"\n[dim]Background Items: {report.error}[/]")
            else:
                rprint(
                    f"\n[bold]Background Items:[/] "
                    f"{len(report.enabled)} running, "
                    f"{len(report.blocked)} switched off but still installed  "
                    f"[dim](System Settings → General → Login Items & Extensions)[/]"
                )
                multi = {k: v for k, v in report.groups().items() if len(v) > 1}
                if multi:
                    rprint(
                        "[dim]Apps with several helpers (these show as repeated names "
                        "in System Settings; they are separate items, not duplicates):[/]"
                    )
                    for app_name, helpers in sorted(multi.items()):
                        off = sum(1 for h in helpers if h.blocked)
                        extra = f", {off} switched off" if off else ""
                        rprint(f"  • {app_name}: {len(helpers)} helpers{extra}")
                if report.blocked:
                    rprint(
                        "[dim]Switched off ≠ removed: the item stays listed until the app is "
                        "uninstalled (use its own uninstaller) or its plist is deleted.[/]"
                    )
                for item in report.blocked_updaters:
                    rprint(
                        f"[yellow]⚠ Updater switched off:[/] {report.group_name(item)} "
                        f"[dim]({updater_label(item)})[/] — this app will not patch itself. "
                        "Turn it back on, or update the app by hand."
                    )
                orphans = report.orphans()
                if orphans:
                    rprint("[yellow]Points to a file that no longer exists (leftover):[/]")
                    for item in orphans[:12]:
                        rprint(f"  • {item.name}  [dim]{item.url}[/]")
                leftovers = report.leftover_hints
                if leftovers:
                    rprint("[yellow]Leftovers / licence checkers still enabled:[/]")
                    for item in leftovers[:12]:
                        rprint(f"  • {item.name}  [dim]{item.item_type.split()[0]}[/]")
                else:
                    rprint("[dim]No obvious leftover helpers (CleanMyMac / Adobe GC / uninstallers).[/]")
        except Exception as e:
            rprint(f"\n[dim]Background Items unavailable: {e}[/]")
    else:
        rprint(
            "\n[dim]Background Items are not scanned automatically. "
            "Open System Settings → General → Login Items & Extensions, "
            "or run: localclean agents --btm[/]"
        )

    # ── Login Items (informational, best-effort) ──────────────────────────
    login_items = try_list_login_items()
    rprint("\n[bold]Login Items:[/] [dim](legacy list; password-free)[/]")
    for item in login_items:
        rprint(f"  • {item}")

    # ── User LaunchAgents ──────────────────────────────────────────────────
    agents_list = list_user_launch_agents()
    if not agents_list:
        rprint("\n[green]No user LaunchAgents found.[/]")
        return

    rprint(f"\n[bold]User LaunchAgents ({len(agents_list)}):[/]")
    rprint("[dim]These are background daemons you can safely disable.[/]\n")

    # Build numbered table with smart defaults
    table = Table(show_lines=True, expand=True)
    table.add_column("#", style="bold", width=3, justify="right")
    table.add_column("Recommended", width=6, justify="center")
    table.add_column("Label", style="cyan")
    table.add_column("File", style="dim")
    table.add_column("Note", style="dim")

    defaults: list[int] = []  # 1-indexed numbers pre-selected for removal

    for i, agent in enumerate(agents_list, start=1):
        remove = _should_remove(agent.label)
        note = _removal_note(agent.label)
        badge = "[red]☒ REMOVE[/]" if remove else "[green]☑ KEEP[/]"
        if remove:
            defaults.append(i)
        table.add_row(str(i), badge, agent.label, agent.path.name, note)

    console.print(table)

    if not execute:
        rprint("\n[dim]Run [bold]localclean agents --execute[/] to interactively select which to remove.[/]")
        return

    # ── Interactive selection ──────────────────────────────────────────────
    default_str = ",".join(str(n) for n in defaults) if defaults else ""

    rprint(f"\n[bold yellow]Which agents to remove?[/]")
    rprint(f"[dim]Enter numbers (comma-separated). Pre-selected: [bold]{default_str or 'none'}[/] (smart defaults)[/]")
    rprint("[dim]Press Enter to accept defaults. Type 'none' to cancel.[/]\n")

    raw = Prompt.ask(
        "Numbers to remove",
        default=default_str if default_str else "none",
    ).strip()

    if raw.lower() in ("", "none", "0", "n"):
        rprint("[yellow]Aborted. No agents removed.[/]")
        return

    # Parse selection
    selected_indices: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            idx = int(part)
            if 1 <= idx <= len(agents_list):
                selected_indices.append(idx)
            else:
                rprint(f"[yellow]  Ignoring out-of-range number: {idx}[/]")
        elif part:
            rprint(f"[yellow]  Ignoring invalid input: '{part}'[/]")

    if not selected_indices:
        rprint("[yellow]No valid agents selected. Nothing removed.[/]")
        return

    selected_agents = [agents_list[i - 1] for i in selected_indices]

    # ── Confirm ────────────────────────────────────────────────────────────
    rprint("\n[bold]Selected for removal:[/]")
    for a in selected_agents:
        rprint(f"  • [cyan]{a.label}[/]  [dim]({a.path.name})[/]")

    from rich.prompt import Confirm
    confirmed = Confirm.ask(f"\nMove {len(selected_agents)} agent(s) to Trash?", default=False)
    if not confirmed:
        rprint("[yellow]Aborted. No agents removed.[/]")
        return

    # ── Execute ────────────────────────────────────────────────────────────
    selected_labels = [a.label for a in selected_agents]
    plan = build_launch_agents_trash_plan(selected_labels=selected_labels)

    if not plan:
        rprint("[yellow]Could not build removal plan.[/]")
        return

    exec_res = execute_trash_plan(plan, dry_run=False, task_name="launch_agents")
    if not exec_res.executed or not exec_res.items_moved:
        rprint("[yellow]No agents removed.[/]")
        return

    # Stop the ones that actually went to Trash; otherwise they keep running
    # until the next logout.
    trashed = [a for a in selected_agents if not a.path.exists()]
    stopped = [a.label for a in trashed if a.loaded and bootout_user_agent(a.label)]

    rprint(f"\n[green]✓ Removed {len(trashed)} agent(s) — recoverable from Trash for ~30 days.[/]")
    if stopped:
        rprint(f"[dim]Stopped now: {', '.join(stopped)}[/]")
    still = [a.label for a in trashed if a.loaded and a.label not in stopped]
    if still:
        rprint(f"[dim]Will stop at next logout: {', '.join(still)}[/]")
    rprint(f"[dim]Report: {exec_res.report_path}[/]")
    rprint("[dim]If you undo, a restored agent starts again at next login.[/]")


def uninstall(
    ctx: typer.Context,
    app_identifier: str = typer.Argument(
        ...,
        help="App name (e.g. 'CleanMyMac') or full path to .app bundle",
    ),
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Actually move discovered leftovers to Trash (dry-run by default).",
    ),
    also_remove_app: bool = typer.Option(
        False, "--also-remove-app",
        help="Also move the main .app bundle itself to Trash (use with extreme caution).",
    ),
):
    """
    High-value App Uninstaller.

    Finds and safely removes all leftovers for an application:
    Application Support, Caches, Preferences, Containers, LaunchAgents, etc.

    Uses Bundle Identifier when available for extremely accurate matching.

    Examples:
        localclean uninstall "CleanMyMac"
        localclean uninstall "CleanMyMac" --execute
        localclean uninstall "/Applications/Adobe Photoshop.app" --execute
    """
    from localclean.uninstaller import uninstall_app

    uninstall_app(
        identifier=app_identifier,
        execute=execute,
        also_remove_app=also_remove_app,
        excludes=_app_config(ctx).global_excludes,
    )
