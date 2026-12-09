#!/usr/bin/env python3
"""
localclean CLI - Privacy-first local macOS cleaner.

Usage:
    localclean scan
    localclean clean --category user_caches --execute
    localclean status
"""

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

app = typer.Typer(
    name="localclean",
    help="Privacy-first, fully local macOS maintenance tool. Dry-run by default. Everything goes to Trash.",
    add_completion=False,
    rich_markup_mode="rich",
)

console = Console()


def version_callback(value: bool):
    if value:
        rprint(f"[bold]localclean[/] v{__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False, "--version", "-V", callback=version_callback, is_eager=True,
        help="Show version and exit"
    ),
    config: Optional[Path] = typer.Option(
        None, "--config", "-c",
        help="Path to config.toml (default: ~/.config/localclean/config.toml)",
        exists=True, file_okay=True, dir_okay=False, readable=True
    ),
):
    """localclean — local-only Mac maintenance you can trust."""
    ctx.obj = {"config": config, "app_config": resolve_config(config)}


def _app_config(ctx: typer.Context) -> AppConfig:
    return (ctx.obj or {}).get("app_config") or resolve_config(None)


@app.command()
def scan(
    ctx: typer.Context,
    category: Optional[str] = typer.Option(
        None, "--category", "-C",
        help="Only scan specific category (user_caches, user_logs, trash, etc.)"
    ),
    detailed: bool = typer.Option(
        False, "--detailed", "-d",
        help="Show per-folder sizes and more detail"
    ),
    include_dev: bool = typer.Option(
        False, "--dev", help="Include developer categories (Xcode, build artifacts)"
    ),
    min_size_mb: Optional[int] = typer.Option(
        None, "--min-size", help="Only show items >= this size in MB"
    ),
):
    """
    Scan for reclaimable space. [bold red]Never deletes anything[/].

    This is the safe command. Review the output carefully before using `clean --execute`.
    """
    console.print(
        Panel.fit(
            "[bold green]localclean scan[/] — Dry run mode (no changes will be made)\n"
            "All sizes are estimates. Nothing will be deleted.",
            border_style="green",
        )
    )

    # Select categories
    if category:
        cat = get_category(category)
        if not cat:
            rprint(f"[red]Unknown category:[/] {category}")
            raise typer.Exit(1)
        categories = [cat]
    else:
        categories = list(CORE_CATEGORIES.values())
        if include_dev:
            categories.extend(DEV_CATEGORIES.values())
        else:
            # Always surface a few more high-value categories even without --dev
            existing_keys = {c.key for c in categories}
            for key in ["old_downloads", "ds_store", "browser_caches"]:
                if key not in existing_keys:
                    c = get_category(key)
                    if c:
                        categories.append(c)

    results: List[ScanResult] = []
    total_bytes = 0
    excludes = _app_config(ctx).global_excludes

    for cat in track(categories, description="Scanning...", console=console):
        res = scan_category(cat, global_excludes=excludes)
        results.append(res)
        total_bytes += res.total_size_bytes

    # Summary table
    table = Table(
        title=f"Reclaimable Space — Total ~{human_size(total_bytes)}",
        show_lines=False,
        expand=True,
    )
    table.add_column("Category", style="cyan", no_wrap=True)
    table.add_column("Size", justify="right", style="yellow")
    table.add_column("Risk", justify="center")
    table.add_column("Items", justify="right")
    table.add_column("Description", style="dim")

    for res in results:
        cat = res.category
        risk_style = {
            RiskLevel.LOW: "green",
            RiskLevel.MEDIUM: "yellow",
            RiskLevel.REVIEW: "orange1",
            RiskLevel.DEVELOPER: "blue",
            RiskLevel.DANGEROUS: "red",
        }.get(cat.risk, "white")

        table.add_row(
            cat.name,
            human_size(res.total_size_bytes),
            f"[{risk_style}]{cat.risk.value}[/]",
            str(len(res.items)),
            cat.description,
        )

    console.print(table)

    # Errors / permission warnings
    has_errors = False
    for res in results:
        if res.errors:
            has_errors = True
            for err in res.errors[:3]:  # limit noise
                rprint(f"[red]  ![/] {err}")

    if has_errors:
        rprint(
            "\n[yellow]Some folders could not be fully scanned (likely permissions).[/]\n"
            "Grant Full Disk Access in System Settings → Privacy & Security for complete results."
        )

    rprint(f"\n[bold]Grand total reclaimable (dry run):[/] [green]{human_size(total_bytes)}[/]")
    rprint("\n[dim]This was a read-only scan. Run [bold]localclean clean --help[/] when ready.[/]")


@app.command()
def clean(
    ctx: typer.Context,
    category: Optional[str] = typer.Option(None, "--category", "-C"),
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Actually perform cleanup (moves items to Trash). Without this, does nothing."
    ),
    force: bool = typer.Option(False, "--force", help="Skip some confirmation prompts (still requires --execute)"),
):
    """
    Clean selected categories.

    [bold red]DANGER:[/] You must pass --execute. Without it this command is a no-op.
    All deletions use send2trash (recoverable from Trash).
    """
    # Default: every core category (same set `scan` shows). Pass -C to limit.
    target_cats = [category] if category else list(CORE_CATEGORIES.keys())

    import fnmatch
    import time as _time

    excludes = _app_config(ctx).global_excludes

    items: list[TrashItem] = []
    skipped_protected = 0
    skipped_excluded = 0
    skipped_recent = 0

    for cat_key in target_cats:
        cat_def = CORE_CATEGORIES.get(cat_key)
        if not cat_def:
            continue

        age_cutoff = (
            _time.time() - (cat_def.min_age_days * 86400)
            if cat_def.min_age_days > 0 else None
        )

        def _is_protected(name: str) -> bool:
            low = name.lower()
            return any(fnmatch.fnmatch(low, pat.lower()) for pat in cat_def.protected_children)

        res = scan_category(cat_def, global_excludes=excludes)
        for scanned in res.items:
            # Honor delete_contents_only: protected parents like ~/Library/Logs
            # and ~/Library/Caches can NEVER be trashed themselves (macOS forbids
            # it). Expand them into their children and trash those instead.
            if cat_def.delete_contents_only and scanned.is_directory:
                # Logs: age-filter each *file*. Folder mtime is useless —
                # writing a new line bumps the directory date and used to
                # skip the whole tree (that is why Run on logs barely moved).
                if cat_def.min_age_days > 0:
                    from localclean.core.scanner import walk_old_files
                    old_files = walk_old_files(
                        scanned.path,
                        cat_def.min_age_days,
                        cat_def.protected_children,
                        excludes,
                    )
                    for old in old_files:
                        items.append(
                            TrashItem(
                                path=old.path,
                                size_bytes=old.size_bytes,
                                category=cat_key,
                                reason=f"{cat_key}: older than {cat_def.min_age_days} days",
                            )
                        )
                    if not old_files:
                        rprint(
                            f"[dim]No {cat_key} files older than "
                            f"{cat_def.min_age_days} days (recent logs are kept).[/]"
                        )
                    continue

                try:
                    children = sorted(scanned.path.iterdir())
                except (PermissionError, OSError) as e:
                    rprint(f"[yellow]Cannot list {scanned.path}: {e}[/]")
                    continue
                for child in children:
                    # Safety gate 1: system-critical caches stay untouched
                    if _is_protected(child.name):
                        skipped_protected += 1
                        continue
                    # Safety gate 1b: user-configured [global_excludes] patterns
                    if _matches_exclude(child, excludes):
                        skipped_excluded += 1
                        continue
                    # Safety gate 2: keep recent files (diagnostic value)
                    if age_cutoff is not None:
                        try:
                            if child.stat().st_mtime > age_cutoff:
                                skipped_recent += 1
                                continue
                        except OSError:
                            pass
                    try:
                        if child.is_file() or child.is_symlink():
                            size = child.stat().st_size
                        else:
                            from localclean.core.scanner import run_du_size
                            size = run_du_size(child, timeout=10) or 0
                    except OSError:
                        size = 0
                    items.append(
                        TrashItem(
                            path=child,
                            size_bytes=size,
                            category=cat_key,
                            reason=f"Standard {cat_key} cleanup (contents of {scanned.path.name})",
                        )
                    )
            else:
                items.append(
                    TrashItem(
                        path=scanned.path,
                        size_bytes=scanned.size_bytes,
                        category=cat_key,
                        reason=f"Standard {cat_key} cleanup",
                    )
                )

    if skipped_protected or skipped_excluded or skipped_recent:
        parts = []
        if skipped_protected:
            parts.append(f"{skipped_protected} system-critical item(s) protected")
        if skipped_excluded:
            parts.append(f"{skipped_excluded} item(s) matched your configured excludes")
        if skipped_recent:
            parts.append(f"{skipped_recent} recent item(s) kept for diagnostics")
        rprint(f"[dim]Safety: {', '.join(parts)}.[/]")

    if not items:
        rprint("[yellow]No items found for the selected categories.[/]")
        return

    exec_result = execute_trash_plan(
        items=items,
        dry_run=not execute,
        task_name="junk_cleanup",
        force=force,
    )

    if exec_result.report_path:
        rprint(f"\n[dim]Report saved to {exec_result.report_path}[/]")

    # Exit non-zero if executed but nothing was actually moved (all errors)
    if execute and exec_result.executed and exec_result.items_moved == 0 and exec_result.errors:
        rprint("[red]No items could be moved to Trash — see errors above.[/]")
        raise typer.Exit(1)


@app.command()
def status(ctx: typer.Context):
    """Show current disk usage, memory pressure, and high-level maintenance suggestions."""
    from localclean.core.health import compute_health
    from localclean.core.machine import detect_machine, human_bytes, read_storage

    console.print(Panel.fit("System Status", border_style="blue"))
    rprint(f"[dim]{profile_label(detect_machine())}[/]\n")

    storage = read_storage()
    if storage.total_bytes:
        rprint(
            f"Internal SSD: [cyan]{human_bytes(storage.free_bytes)} free[/] "
            f"of {human_bytes(storage.total_bytes)} ({storage.free_pct:.0f}%)"
        )
    report = compute_health()
    rprint(f"Health: [{report.color}]{report.score}/100 — {report.label}[/]")

    rprint("\n[bold]Recommended next steps:[/]")
    rprint("  [bold green]localclean check[/]         — full score + checklist")
    rprint("  [bold green]localclean memory[/]        — 16 GB RAM advisor")
    rprint("  [bold green]localclean large[/]         — large & old files")
    rprint("  [bold green]localclean scan[/]          — reclaimable junk")
    rprint("  [bold green]localclean agents[/]        — Launch Agents + Background Items")


@app.command()
def doctor(ctx: typer.Context):
    """Check environment: this Mac, permissions, Full Disk Access, config."""
    from localclean.core.machine import detect_machine

    console.print("[bold]localclean doctor[/] — environment & permission check\n")
    profile = detect_machine()
    rprint(f"Machine: [cyan]{profile_label(profile)}[/]")
    if profile.model_id:
        rprint(f"Model ID: [dim]{profile.model_id}[/]")
    if profile.performance_cores:
        rprint(
            f"Cores: [cyan]{profile.logical_cpus}[/] "
            f"({profile.performance_cores}P + {profile.efficiency_cores}E)"
        )
    rprint(f"Python: [cyan]{sys.version.split()[0]}[/]")

    cfg = _app_config(ctx)
    if cfg.loaded:
        rprint(f"Config: [green]loaded[/]  [dim]{cfg.path}[/]")
    else:
        rprint(
            f"Config: [yellow]defaults (no file)[/]  [dim]copy config.example.toml to {cfg.path}[/]"
        )

    probe_paths = [
        Path("/Library/Caches"),
        Path.home() / "Library/Caches",
    ]
    accessible = 0
    for p in probe_paths:
        try:
            if p.exists() and os.access(p, os.R_OK):
                accessible += 1
        except Exception:
            pass

    if accessible == len(probe_paths):
        rprint("[green]✓[/] Can read common cache locations (good)")
    else:
        rprint("[yellow]⚠[/] Some locations not readable without Full Disk Access")

    rprint("\n[bold]For best results:[/]")
    rprint("  System Settings → Privacy & Security → Full Disk Access")
    rprint("  Add the Python from your localclean venv (or a small .command launcher)")
    if macos_major(profile.macos_version) >= 26:
        rprint("  [dim]Background Items: System Settings → Login Items, or localclean agents --btm[/]")


@app.command()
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


@app.command(hidden=True)
def health(ctx: typer.Context):
    """Old name for `check` — kept so existing habits and scripts still work."""
    check(ctx)


@app.command(hidden=True)
def diagnostics(ctx: typer.Context):
    """Old name for `check` — kept so existing habits and scripts still work."""
    check(ctx)


@app.command()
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


@app.command()
def check(ctx: typer.Context):
    """
    Full safe diagnostics: Health Score, checklist and detailed checks.

    Comprehensive, read-only diagnostics + clear recommendations.
    Nothing is executed until you explicitly run the suggested commands with --execute.
    """
    from localclean.core.health import badge, compute_health
    from localclean.core.machine import detect_machine

    profile = detect_machine()
    console.print(Panel.fit(
        "Mac Mini Full Safe Diagnostics + Recommendations",
        border_style="cyan",
        subtitle=profile_label(profile),
    ))

    report = compute_health()
    console.print(
        f"\n[bold]Mac Mini Health Score:[/] [{report.color}]{report.score}/100 — {report.label}[/]"
    )

    table = Table(title="Health Checklist", show_lines=True)
    table.add_column("Area", style="cyan")
    table.add_column("Status")
    table.add_column("Details")
    table.add_column("Action", style="dim")
    for row in report.checklist:
        table.add_row(row.area, badge(row.status), row.details, row.action)
    console.print(table)

    # ============================================
    # SECTION 2: DETAILED SAFE DIAGNOSTICS
    # ============================================
    console.print("\n[bold cyan]Detailed Safe Diagnostics[/]")

    # Power & Sleep
    try:
        pmset = subprocess.run(["pmset", "-g"], capture_output=True, text=True, timeout=5).stdout.strip()
        console.print(Panel(pmset, title="Power Settings", border_style="dim"))
    except Exception:
        pass

    # External drive / assertion impact
    try:
        assertions = subprocess.run(["pmset", "-g", "assertions"], capture_output=True, text=True, timeout=6).stdout
        if "ExternalMedia" in assertions or "PreventSystemSleep" in assertions:
            console.print("[yellow]External drives or processes are actively preventing sleep.[/]")
    except Exception:
        pass

    # Storage details
    try:
        disk = subprocess.run(["diskutil", "info", "/"], capture_output=True, text=True, timeout=5).stdout
        if "SMART Status: Verified" in disk:
            console.print("[green]Internal SSD SMART: Verified[/]")
    except Exception:
        pass

    # ============================================
    # SECTION 3: RECOMMENDED ACTIONS (BEFORE EXECUTE)
    # ============================================
    rprint(
        "\n[dim]Background Items (Adobe GC, leftover CleanMyMac, etc.) "
        "are not scanned here. "
        "Review in System Settings → General → Login Items & Extensions, "
        "or run: localclean agents --btm[/]"
    )

    console.print(Panel(
        "[bold]Recommended Actions (Review Before Running)[/]\n\n"
        "These are all safe and explicit. Nothing runs automatically.\n\n"
        "1. See what is using 16 GB unified memory:\n"
        "   localclean memory\n\n"
        "2. If swap/compressor is high, preview a safe cache purge:\n"
        "   localclean memory --relieve\n"
        "   localclean memory --relieve --execute\n\n"
        "3. Large & old files (Downloads/Desktop/Documents):\n"
        "   localclean large\n\n"
        "4. Review Launch Agents + Background Items:\n"
        "   localclean agents\n\n"
        "5. Smoothness tune (fonts + Launch Services, no agent wipe):\n"
        "   localclean smooth\n\n"
        "Always review what will be done before adding --execute.",
        title="Recommended Next Steps",
        border_style="green"
    ))


@app.command()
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


@app.command()
def privacy(
    ctx: typer.Context,
    execute: bool = typer.Option(False, "--execute", "-x", help="Move selected privacy data to Trash."),
    browsers: bool = typer.Option(
        False, "--browsers",
        help="Include Safari/Chrome/Brave/Edge/Arc/Firefox cookies and history (logs you out).",
    ),
    force: bool = typer.Option(False, "--force", help="Skip confirmation (GUI). Requires --execute."),
):
    """
    Privacy sweep — recents, saved windows, Quick Look thumbs, clipboard.

    Default is the SAFE group only. Add --browsers to clear cookies/history
    (you will be signed out of websites). Dry-run until --execute.
    """
    from localclean.categories.privacy import (
        build_privacy_plan, clear_clipboard, collect_privacy_targets,
    )
    from localclean.core.executor import execute_trash_plan
    from localclean.core.machine import human_bytes

    targets = collect_privacy_targets(include_browsers=True)
    shown = [t for t in targets if t.group == "safe" or browsers]

    console.print(Panel.fit(
        "[bold cyan]localclean privacy[/] — Privacy sweep\n"
        f"Mode: {'[red]EXECUTE[/]' if execute else '[green]DRY RUN[/]'}  ·  "
        f"Browsers: {'yes (you will be signed out)' if browsers else 'no (pass --browsers)'}",
        border_style="cyan",
    ))

    table = Table(show_lines=False, expand=True)
    table.add_column("Group")
    table.add_column("Item", style="cyan")
    table.add_column("Size", justify="right", style="yellow")
    table.add_column("Note", style="dim")
    for t in shown:
        table.add_row(t.group, t.label, human_bytes(t.size_bytes) if t.size_bytes else "—", t.note)
    console.print(table)

    if not execute:
        rprint("\n[dim]Add --execute for the safe group. Add --browsers --execute to include cookies/history.[/]")
        return

    if browsers and not force:
        from rich.prompt import Confirm
        if not Confirm.ask("Clear browser cookies and history (you will be signed out)?", default=False):
            rprint("[yellow]Aborted.[/]")
            return

    plan = build_privacy_plan(
        include_browsers=browsers,
        excludes=_app_config(ctx).global_excludes,
    )
    if plan:
        execute_trash_plan(plan, dry_run=False, task_name="privacy", force=True)
    clip = clear_clipboard()
    rprint(f"[green]{clip}[/]")


@app.command()
def protect(
    ctx: typer.Context,
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Trash known PUA leftovers only (not unsigned-but-unknown apps).",
    ),
    force: bool = typer.Option(False, "--force", help="Skip confirmation (GUI)."),
):
    """
    Local threat check — XProtect/Gatekeeper status + known adware leftovers.

    Not a cloud antivirus. No signature downloads. Known-bad paths (MacKeeper,
    Genieo, leftover CleanMyMac agents, etc.) can be trashed with --execute.
    """
    from localclean.protect import execute_protect, scan_threats
    from localclean.core.machine import human_bytes

    console.print(Panel.fit(
        "[bold cyan]localclean protect[/] — Local threat check\n"
        "No cloud. Apple XProtect remains the real on-device scanner.",
        border_style="cyan",
    ))
    report = scan_threats()
    rprint(f"XProtect:   [cyan]{report.xprotect}[/]")
    rprint(f"Gatekeeper: [cyan]{report.gatekeeper}[/]")
    rprint(f"SIP:        [cyan]{report.sip}[/]")
    rprint(f"Quarantined downloads: [cyan]{report.quarantined_downloads}[/] (info only)")

    if not report.hits:
        rprint("\n[green]No known PUA leftovers or unsigned user agents flagged.[/]")
        return

    table = Table(title="Findings", show_lines=True, expand=True)
    table.add_column("Kind")
    table.add_column("Item", style="cyan")
    table.add_column("Size", justify="right", style="yellow")
    table.add_column("Trash?", justify="center")
    table.add_column("Note", style="dim")
    for h in report.hits:
        table.add_row(
            h.kind,
            h.title,
            human_bytes(h.size_bytes),
            "admin" if h.needs_admin else ("yes" if h.trashable else "review"),
            (str(h.path) if h.path else "") + (" — " + h.note if h.note else ""),
        )
    console.print(table)

    if not execute:
        rprint("\n[dim]Add --execute to move [bold]known PUA leftovers[/] to Trash. Unsigned-unknown stays.[/]")
        return

    if report.trashable and any(h.needs_admin for h in report.trashable):
        rprint("[yellow]Some files are owned by root. macOS will ask for your login password.[/]")
    moved, errors = execute_protect(report)
    if moved:
        rprint(f"[green]Moved {moved} leftover(s) to Trash.[/]")
    if errors:
        for err in errors:
            rprint(f"[red]{err}[/]")
        raise typer.Exit(1)
    if not moved:
        rprint("[yellow]Nothing was moved.[/]")
        raise typer.Exit(1)


@app.command()
def updates(
    ctx: typer.Context,
    offline: bool = typer.Option(
        False, "--offline",
        help="Skip checks that contact Apple / the App Store (softwareupdate, mas).",
    ),
    verify_signatures: bool = typer.Option(
        False, "--verify-signatures",
        help="Also run codesign --verify on every app in /Applications (slow).",
    ),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
):
    """
    Security update status — macOS + firmware, XProtect, and your apps.

    Read-only: nothing is installed or changed. On Apple silicon, firmware
    updates come inside macOS updates, so the macOS check covers both.

    Checks:
      - Pending macOS / Apple updates (softwareupdate --list; contacts Apple)
      - Automatic update switches, incl. Security Responses and XProtect data
      - When XProtect's malware definitions last changed
      - Outdated Homebrew casks/formulae and App Store apps (if brew / mas installed)
      - App updaters you switched off in Login Items
      - Third-party apps unchanged for over a year (offline hint)
      - With --verify-signatures: apps whose code signature is broken

    Examples:
        localclean updates                      # full check (~1 min)
        localclean updates --offline            # no network
        localclean updates --verify-signatures  # + signature check (slow)
    """
    import json as _json
    import sys as _sys
    from localclean.maintenance.updates import run_updates_check

    if as_json:
        real_stdout = _sys.stdout
        _sys.stdout = _sys.stderr
        try:
            report = run_updates_check(online=not offline, signatures=verify_signatures)
        finally:
            _sys.stdout = real_stdout
        print(_json.dumps(report.to_json(), indent=2))
        return

    console.print(Panel.fit(
        "[bold magenta]localclean updates[/] — security update status\n"
        "[dim]Read-only. Nothing is installed or changed.[/]",
        border_style="magenta",
    ))
    msg = "Checking"
    if not offline:
        msg += " with Apple (can take a minute)"
    if verify_signatures:
        msg += ", verifying app signatures"
    with console.status(f"[dim]{msg}…[/]"):
        report = run_updates_check(online=not offline, signatures=verify_signatures)

    fw = f" · firmware {report.firmware}" if report.firmware else ""
    rprint(f"\nmacOS {report.macos_version} ({report.build}){fw}")
    if report.online_checked and not any(p.is_macos for p in report.pending):
        rprint("[green]✓ macOS is up to date[/]" + (" [dim](firmware included)[/]" if report.apple_silicon else ""))
    if report.apple_silicon:
        rprint("[dim]Apple silicon: firmware updates arrive with macOS updates.[/]")
    if report.xprotect_version or report.xprotect_last_change:
        rprint(f"XProtect: {report.xprotect_version or '?'}"
               f"  [dim]last changed {report.xprotect_last_change[:10] or 'unknown'}[/]")

    auto = report.auto_settings
    from localclean.maintenance.updates import AUTO_SETTINGS
    rprint("\n[bold]Automatic updates[/]")
    for key, label, _ in AUTO_SETTINGS:
        v = auto.get(key)
        mark = "[green]on[/]" if v else "[red]off[/]" if v is False else "[dim]on (macOS default)[/]"
        rprint(f"  {label}: {mark}")

    findings = report.findings()
    order = {"bad": 0, "warn": 1, "info": 2}
    findings.sort(key=lambda f: order.get(f.severity, 3))
    actionable = [f for f in findings if f.severity != "info"]
    info = [f for f in findings if f.severity == "info"]

    if actionable:
        table = Table(title="Needs attention", show_lines=False, expand=True)
        table.add_column("", width=2)
        table.add_column("Area", style="bold", width=14)
        table.add_column("Finding")
        table.add_column("What to do", style="dim")
        for f in actionable:
            icon = "[red]●[/]" if f.severity == "bad" else "[yellow]●[/]"
            table.add_row(icon, f.area, f.text, f.action)
        console.print()
        console.print(table)
    else:
        rprint("\n[green]✓ Nothing needs attention.[/]")

    if info:
        rprint("\n[bold]For your information[/]")
        for f in info[:15]:
            rprint(f"  • {f.text}  [dim]{f.action}[/]")
        if len(info) > 15:
            rprint(f"  [dim]… and {len(info) - 15} more (see --json)[/]")

    notes = [n for n in (report.brew_note and f"Homebrew: {report.brew_note}",
                         report.mas_note and f"App Store: {report.mas_note}") if n]
    if not report.online_checked and not offline and report.online_error:
        notes.append(f"macOS check failed: {report.online_error}")
    if offline:
        notes.append("macOS update check skipped (--offline)")
    if not verify_signatures:
        notes.append("App signatures not checked (add --verify-signatures)")
    for n in notes:
        rprint(f"[dim]{n}[/]")


@app.command()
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


@app.command("history")
def history_cmd(ctx: typer.Context):
    """Show recent Mac Mini health scores (local JSONL)."""
    from localclean.core.history import read_history

    rows = read_history(20)
    if not rows:
        rprint("[yellow]No history yet. Run localclean check once.[/]")
        return
    table = Table(title="Health history", show_lines=False)
    table.add_column("When", style="dim")
    table.add_column("Score", justify="right")
    table.add_column("Memory")
    table.add_column("Disk free")
    for r in rows:
        table.add_row(
            str(r.get("ts", "")),
            str(r.get("score", "")),
            str(r.get("memory", "")),
            f"{r.get('disk_free_pct', '')}%",
        )
    console.print(table)


@app.command()
def large(
    ctx: typer.Context,
    min_size: Optional[int] = typer.Option(
        None, "--min-size",
        help="Minimum size in MB (default from config, else 100).",
    ),
    min_age: Optional[int] = typer.Option(
        None, "--min-age",
        help="Only files older than this many days (0 = ignore age). Default from config.",
    ),
    volumes: bool = typer.Option(
        False, "--volumes",
        help="Also scan mounted volumes (BookStudio etc.). Off by default.",
    ),
):
    """
    Find large or old files in Downloads, Desktop, Documents, Movies, Pictures.

    External disks are skipped unless you pass --volumes — a 3 TB USB library
    is not junk. This command never deletes; it only lists.
    """
    from localclean.categories.large_files import scan_large_files
    from localclean.core.machine import human_bytes

    cfg = _app_config(ctx)
    size_mb = min_size if min_size is not None else cfg.large_files_min_size_mb
    age_days = min_age if min_age is not None else cfg.large_files_min_age_days
    include_volumes = volumes or cfg.large_files_include_volumes

    console.print(Panel.fit(
        "[bold cyan]localclean large[/] — Large & Old Files\n"
        f"Min size: {size_mb} MB  ·  Min age: {age_days} days  ·  "
        f"Volumes: {'yes' if include_volumes else 'no (pass --volumes)'}\n"
        "[dim]Read-only. Nothing is deleted.[/]",
        border_style="cyan",
    ))

    result = scan_large_files(
        min_size_mb=size_mb,
        min_age_days=age_days,
        include_volumes=include_volumes,
    )

    if result.skipped_roots:
        rprint(
            "[dim]Skipped volumes: "
            + ", ".join(Path(p).name for p in result.skipped_roots)
            + "[/]"
        )

    if not result.hits:
        rprint("[green]No files above the threshold in the scanned folders.[/]")
        return

    table = Table(
        title=f"{len(result.hits)} files · {human_bytes(result.total_bytes)}",
        show_lines=False,
        expand=True,
    )
    table.add_column("Size", justify="right", style="yellow")
    table.add_column("Age", justify="right")
    table.add_column("Path", style="cyan", overflow="fold")
    for hit in result.hits:
        table.add_row(human_bytes(hit.size_bytes), f"{hit.age_days}d", str(hit.path))
    console.print(table)
    rprint("\n[dim]Review in Finder, then trash by hand or: localclean clean --category old_downloads[/]")


@app.command()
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



@app.command()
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


@app.command()
def ubinary(
    ctx: typer.Context,
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Actually strip Intel slices. Without this, shows what would be changed (dry-run).",
    ),
    modify_apps: bool = typer.Option(
        False, "--modify-apps",
        help="Required with --execute. Thinning replaces each app's code signature with an ad-hoc one.",
    ),
    use_sudo: bool = typer.Option(
        False, "--sudo",
        help="Use sudo for file operations (required for /Applications on most Macs).",
    ),
    frameworks: bool = typer.Option(
        False, "--frameworks", "-f",
        help="Also scan bundled frameworks inside each .app (slower, higher total saving).",
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v",
        help="Print per-app progress during scan.",
    ),
    min_saving_mb: int = typer.Option(
        1, "--min-saving",
        help="Only include binaries with estimated saving above this threshold (MB).",
    ),
):
    """
    Strip Intel (x86_64) slices from fat binaries — M2 Mac Mini specific.

    On Apple Silicon every fat app ships with ARM64 (what your M2 runs) and
    x86_64 (Intel code — dead weight). This command finds and removes the Intel
    slice using macOS's built-in `lipo` tool, then re-signs with an ad-hoc
    signature. Report-only unless you pass both --execute and --modify-apps.

    [bold]Safety guarantees:[/]
    - App Store apps are [bold red]always skipped[/] (receipt file detected)
    - SIP-protected system paths are always skipped
    - Each binary is verified before the original is replaced
    - Re-signed with `codesign --force --sign -`; if that fails the original is restored
    - [bold red]The developer signature is lost[/]: hardened-runtime apps, keychain/iCloud
      entitlements and Sparkle-style updaters can break. Time Machine is the only undo.
    - Full report saved to ~/localclean/reports/

    [bold]Typical saving: 2-10 GB[/] depending on apps installed.

    [dim]Examples:[/]
        [dim]localclean ubinary                  # Scan + preview (safe)[/]
        [dim]localclean ubinary --frameworks     # Include bundled frameworks[/]
        [dim]localclean ubinary --execute --modify-apps --sudo   # Actually thin (risky)[/]
    """
    from localclean.categories.universal_binaries import (
        scan_universal_binaries,
        display_scan_results,
        execute_thinning,
        generate_thinning_report,
        _human_size,
    )
    from rich.prompt import Confirm
    from localclean.core.machine import detect_machine

    if not detect_machine().is_apple_silicon:
        rprint(
            "[red]ubinary only runs on Apple Silicon Macs.[/] On an Intel Mac the Intel "
            "code is what the Mac actually runs, so removing it would break apps."
        )
        raise typer.Exit(1)

    if execute and not modify_apps:
        rprint(
            "[yellow]--execute alone does not modify apps. Thinning replaces each app's code "
            "signature; add --modify-apps to proceed. Running report-only.[/]"
        )
        execute = False

    console.print(
        Panel.fit(
            "[bold cyan]localclean ubinary[/] — Universal Binaries (Intel slice removal)\n"
            f"Mode: {'[bold red]EXECUTE[/]' if execute else '[bold green]DRY RUN (safe)[/]'}\n"
            "Targets: /Applications and ~/Applications\n"
            "[dim]App Store apps and SIP-protected paths are always skipped.[/]",
            border_style="cyan",
        )
    )

    # Scan
    rprint("\n[bold]Phase 1: Scanning for fat binaries...[/]")
    scan = scan_universal_binaries(
        include_frameworks=frameworks,
        verbose=verbose,
        excludes=_app_config(ctx).global_excludes,
    )

    if not scan.candidates:
        rprint("[green]No universal binaries found. Your apps may already be ARM64-native.[/]")
        return

    # Filter by minimum saving threshold
    min_bytes = min_saving_mb * 1024 * 1024
    candidates = [c for c in scan.candidates if c.estimated_saving_bytes >= min_bytes]

    if not candidates:
        rprint(f"[yellow]No binaries found with saving >= {min_saving_mb} MB.[/]")
        return

    # Display results
    rprint("\n[bold]Phase 2: Results[/]")
    display_scan_results(scan)

    if not execute:
        rprint(
            "\n[dim]This was a dry-run scan. No changes were made.[/]\n"
            "[dim]Add [bold]--execute --modify-apps --sudo[/] only if you accept losing app signatures.[/]\n"
            "[dim]Tip: Time Machine backup recommended before executing.[/]"
        )
        results = execute_thinning(candidates, dry_run=True)
        report_path = generate_thinning_report(results, dry_run=True)
        rprint(f"\n[dim]Dry-run report saved to {report_path}[/]")
        return

    # Confirmation gate
    sudo_note = " [bold](sudo mode — you may be prompted for your password)[/]" if use_sudo else ""
    rprint(
        f"\n[bold yellow]You are about to modify app binaries on disk.{sudo_note}[/]\n"
        "Each app is re-signed ad-hoc, which REPLACES the developer signature:\n"
        "  - Hardened-runtime apps, keychain/iCloud entitlements and in-app updaters may break\n"
        "  - If re-signing fails the original binary is restored; otherwise there is no undo\n"
        "  - Time Machine backup recommended before proceeding\n"
        "  - App Store apps are already excluded automatically\n"
        f"  - {len(candidates)} binaries across {len({c.app_name for c in candidates})} apps will be thinned\n"
        f"  - Estimated saving: [green]{_human_size(sum(c.estimated_saving_bytes for c in candidates))}[/]"
    )

    confirmed = Confirm.ask("\nProceed with stripping Intel slices?", default=False)
    if not confirmed:
        rprint("[yellow]Aborted. No changes made.[/]")
        return

    # Execute
    rprint("\n[bold]Phase 3: Stripping Intel slices...[/]")
    results = execute_thinning(candidates, dry_run=False, use_sudo=use_sudo)

    # Report
    report_path = generate_thinning_report(results, dry_run=False)

    succeeded = sum(1 for r in results if r.success)
    failed = sum(1 for r in results if not r.success)
    total_saved = sum(r.bytes_saved for r in results if r.success)

    console.print(
        Panel(
            f"[bold]Done.[/]\n\n"
            f"  Thinned:   [green]{succeeded}[/] binaries\n"
            f"  Failed:    [{'red' if failed else 'dim'}]{failed}[/] binaries\n"
            f"  Reclaimed: [green]{_human_size(total_saved)}[/]\n\n"
            f"  Report: [cyan]{report_path}[/]",
            title="Universal Binaries Complete",
            border_style="green" if not failed else "yellow",
        )
    )

    if failed:
        rprint("\n[yellow]Some binaries could not be thinned (see report for details).[/]")
        rprint("[dim]Common causes: permission denied, binary already ARM64-only, app running.[/]")


@app.command()
def languages(
    ctx: typer.Context,
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Actually remove unused language folders (moves to Trash). Without this, dry-run only.",
    ),
    force: bool = typer.Option(
        False, "--force",
        help="Skip confirmation prompt (for GUI/scripted use). Requires --execute.",
    ),
    keep: Optional[str] = typer.Option(
        None, "--keep",
        help="Comma-separated language codes to keep, e.g. 'en,fr,de'. Defaults to English variants.",
    ),
    frameworks: bool = typer.Option(
        False, "--frameworks", "-f",
        help="Also scan inside bundled frameworks (slower, higher saving).",
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v",
        help="Print per-app progress during scan.",
    ),
):
    """
    Remove unused language files (.lproj folders) from app bundles.

    Every app ships with 30+ translations. On a UK Mac you only need English.
    French, Japanese, German, Arabic and 25+ more sit unused in every bundle.

    [bold]Typical saving: 3–7 GB[/] across /Applications.

    [bold]Safety guarantees:[/]
    - All deletions go through [bold]send2trash[/] — recoverable for ~30 days
    - App Store apps always skipped (would break App Store updates)
    - SIP-protected paths always skipped
    - Base.lproj always kept (required app structure)

    [dim]Examples:[/]
        [dim]localclean languages                    # Scan + preview (safe)[/]
        [dim]localclean languages --execute          # Move unused langs to Trash[/]
        [dim]localclean languages --keep "en,fr"     # Keep English + French[/]
        [dim]localclean languages --frameworks       # Include bundled frameworks[/]
    """
    from localclean.categories.language_files import (
        scan_language_files,
        display_scan_results,
        execute_language_removal,
        generate_language_report,
        DEFAULT_KEEP_LANGUAGES,
        _human_size,
    )
    from rich.prompt import Confirm

    # Build keep set
    if keep:
        keep_set = {lang.strip() for lang in keep.split(",")} | {"Base"}
    else:
        keep_set = DEFAULT_KEEP_LANGUAGES

    console.print(
        Panel.fit(
            "[bold cyan]localclean languages[/] — Unused Language Files\n"
            f"Mode: {'[bold red]EXECUTE[/]' if execute else '[bold green]DRY RUN (safe)[/]'}\n"
            f"Keeping: {', '.join(sorted(keep_set))}\n"
            "[dim]Deletions go to Trash — recoverable. App Store apps skipped.[/]",
            border_style="cyan",
        )
    )

    # Scan
    rprint("\n[bold]Phase 1: Scanning for unused language folders...[/]")
    scan = scan_language_files(
        keep_languages=keep_set,
        include_frameworks=frameworks,
        verbose=verbose,
        excludes=_app_config(ctx).global_excludes,
    )

    if not scan.candidates:
        rprint("[green]No unused language files found.[/]")
        return

    # Display
    rprint("\n[bold]Phase 2: Results[/]")
    display_scan_results(scan)

    if not execute:
        rprint(
            "\n[dim]Dry-run complete. No changes made.[/]\n"
            "[dim]Add [bold]--execute[/] to move unused languages to Trash.[/]"
        )
        results = execute_language_removal(scan.candidates, dry_run=True)
        report_path = generate_language_report(results, dry_run=True)
        rprint(f"\n[dim]Report saved to {report_path}[/]")
        return

    # Confirmation gate
    rprint(
        f"\n[bold yellow]About to move {len(scan.candidates)} language folders to Trash.[/]\n"
        f"  Apps affected: {scan.app_count}\n"
        f"  Estimated saving: [green]{_human_size(scan.total_size)}[/]\n"
        "  All items recoverable from Trash for ~30 days."
    )

    if not force:
        confirmed = Confirm.ask("\nProceed?", default=False)
        if not confirmed:
            rprint("[yellow]Aborted. No changes made.[/]")
            return

    # Execute
    rprint("\n[bold]Phase 3: Removing unused language folders...[/]")
    results = execute_language_removal(scan.candidates, dry_run=False)

    # Report
    report_path = generate_language_report(results, dry_run=False)

    succeeded = sum(1 for r in results if r.success)
    failed = sum(1 for r in results if not r.success)
    total_freed = sum(r.bytes_freed for r in results if r.success)

    console.print(
        Panel(
            f"[bold]Done.[/]\n\n"
            f"  Removed:  [green]{succeeded}[/] language folders\n"
            f"  Failed:   [{'red' if failed else 'dim'}]{failed}[/]\n"
            f"  Freed:    [green]{_human_size(total_freed)}[/]\n\n"
            f"  Report: [cyan]{report_path}[/]",
            title="Language Files Complete",
            border_style="green" if not failed else "yellow",
        )
    )


@app.command()
def devclean(
    ctx: typer.Context,
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Actually run the cleanup. Without this, dry-run only.",
    ),
    force: bool = typer.Option(
        False, "--force",
        help="Skip confirmation prompt (for GUI/scripted use). Requires --execute.",
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v",
        help="Show extra detail per tool.",
    ),
):
    """
    App-specific cache cleanup for developer tools.

    Targets: Homebrew, Node/npm, Python/pip, Cursor.
    LM Studio models are shown for awareness — never touched automatically.

    [bold]Methods:[/]
    - Homebrew: [dim]brew cleanup --prune=all[/] (native, safest)
    - npm:      [dim]npm cache clean --force[/] (native)
    - pip:      send2trash (recoverable)
    - Cursor:   send2trash (recoverable)

    [dim]Examples:[/]
        [dim]localclean devclean           # Scan + preview[/]
        [dim]localclean devclean --execute  # Actually clean[/]
    """
    from localclean.categories.dev_tools import scan_dev_tools, display_dev_scan, execute_dev_cleanup

    console.print(
        Panel.fit(
            "[bold cyan]localclean devclean[/] — Developer Tool Cache Cleanup\n"
            f"Mode: {'[bold red]EXECUTE[/]' if execute else '[bold green]DRY RUN (safe)[/]'}\n"
            "[dim]Homebrew · npm · pip · Cursor · LM Studio (info only)[/]",
            border_style="cyan",
        )
    )

    rprint("\n[bold]Scanning...[/]")
    excludes = _app_config(ctx).global_excludes
    result = scan_dev_tools(excludes=excludes)

    rprint("\n[bold]Results:[/]\n")
    display_dev_scan(result)

    if not result.targets:
        rprint("\n[green]No clearable dev caches found.[/]")
        return

    if not execute:
        rprint(
            f"\n[dim]Dry-run complete. {_human_size_local(result.total_clearable)} identified.[/]\n"
            "[dim]Add [bold]--execute[/] to clean.[/]"
        )
        return

    if not force:
        from rich.prompt import Confirm
        confirmed = Confirm.ask(
            f"\nClean {len(result.targets)} cache location(s) "
            f"({_human_size_local(result.total_clearable)})?",
            default=False,
        )
        if not confirmed:
            rprint("[yellow]Aborted.[/]")
            return

    execute_dev_cleanup(result.targets, dry_run=False, excludes=excludes)


def _human_size_local(num_bytes: int) -> str:
    for unit in ["B", "KB", "MB", "GB"]:
        if num_bytes < 1024.0:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


@app.command()
def undo(
    ctx: typer.Context,
    report: Optional[str] = typer.Option(
        None, "--report", "-r",
        help="Path to a specific report JSON to undo. Defaults to the most recent.",
    ),
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Actually restore items from Trash. Without this, dry-run only.",
    ),
    list_reports: bool = typer.Option(
        False, "--list", "-l",
        help="List all available reports and exit.",
    ),
):
    """
    Restore items from a previous localclean cleanup.

    Reads a cleanup report (JSON), finds each item in your Trash,
    and moves it back to its original location.

    [bold]Safety:[/]
    - Dry-run by default — shows what would be restored
    - Only restores items that are still in Trash
    - Never overwrites existing files at the destination
    - The report itself is never deleted

    [dim]Examples:[/]
        [dim]localclean undo                  # Preview restore of last cleanup[/]
        [dim]localclean undo --execute        # Restore last cleanup[/]
        [dim]localclean undo --list           # Show all available reports[/]
        [dim]localclean undo --report path/to/report.json --execute[/]
    """
    report_dir = Path.home() / "localclean" / "reports"

    # ── List mode ───────────────────────────────────────────────────────────────
    if list_reports:
        json_reports = sorted(report_dir.glob("*.json"), reverse=True)
        if not json_reports:
            rprint("[yellow]No reports found in ~/localclean/reports/[/]")
            return
        table = Table(title="Available Cleanup Reports", show_lines=True)
        table.add_column("#", width=3, justify="right")
        table.add_column("Timestamp", style="cyan")
        table.add_column("Task", style="bold")
        table.add_column("Items", justify="right")
        table.add_column("Size", justify="right", style="green")
        table.add_column("File", style="dim")
        for i, p in enumerate(json_reports[:20], 1):
            try:
                import json as _json
                data = _json.loads(p.read_text())
                if not data.get("executed", False):
                    continue
                table.add_row(
                    str(i),
                    data.get("timestamp", "?"),
                    data.get("task", "?"),
                    str(data["summary"]["items_moved"]),
                    data["summary"]["total_size_human"],
                    p.name,
                )
            except Exception:
                continue
        console.print(table)
        rprint("\n[dim]Use --report <filename> to undo a specific report.[/]")
        return

    # ── Find report ──────────────────────────────────────────────────────────────
    import json as _json

    if report:
        report_path = Path(report)
        if not report_path.is_absolute():
            report_path = report_dir / report
        if not report_path.exists():
            rprint(f"[red]Report not found:[/] {report_path}")
            raise typer.Exit(1)
    else:
        # Use latest executed report
        json_reports = sorted(
            [p for p in report_dir.glob("*.json")],
            reverse=True,
        )
        executed_reports = []
        for p in json_reports:
            try:
                data = _json.loads(p.read_text())
                if data.get("executed") and data["summary"]["items_moved"] > 0:
                    executed_reports.append(p)
            except Exception:
                continue
        if not executed_reports:
            rprint("[yellow]No executed cleanup reports found. Nothing to undo.[/]")
            raise typer.Exit(0)
        report_path = executed_reports[0]

    # ── Load report ────────────────────────────────────────────────────────────
    try:
        data = _json.loads(report_path.read_text())
    except Exception as e:
        rprint(f"[red]Could not read report:[/] {e}")
        raise typer.Exit(1)

    timestamp   = data.get("timestamp", "?")
    task        = data.get("task", "?")
    items       = data.get("items", [])
    items_moved = data["summary"]["items_moved"]
    total_size  = data["summary"]["total_size_human"]

    console.print(Panel.fit(
        f"[bold cyan]localclean undo[/]\n"
        f"Report:  [dim]{report_path.name}[/]\n"
        f"Task:    {task}\n"
        f"Time:    {timestamp}\n"
        f"Items:   {items_moved} moved ({total_size})\n"
        f"Mode:    {'[bold red]EXECUTE[/]' if execute else '[bold green]DRY RUN[/]'}",
        border_style="cyan",
    ))

    if not items:
        rprint("[yellow]No items in this report.[/]")
        return

    # ── Find each item in Trash ──────────────────────────────────────────────────
    trash = Path.home() / ".Trash"

    from typing import NamedTuple
    class RestoreCandidate(NamedTuple):
        original_path: Path
        trash_path: Optional[Path]
        size_human: str
        status: str  # 'found' | 'missing' | 'exists'

    candidates = []
    for item in items:
        original = Path(item["path"])
        size_human = item.get("size_human", "?")

        # Safety: never restore if destination already exists
        if original.exists():
            candidates.append(RestoreCandidate(
                original_path=original,
                trash_path=None,
                size_human=size_human,
                status="exists",
            ))
            continue

        # Find in Trash by name (send2trash preserves filename)
        name = original.name
        trash_candidate = trash / name

        # Also check numbered variants: filename (1).ext, filename (2).ext etc.
        if not trash_candidate.exists():
            import re as _re
            stem = original.stem
            suffix = original.suffix
            matches = [
                p for p in trash.iterdir()
                if p.stem.startswith(stem) and p.suffix == suffix
                and _re.match(rf"{_re.escape(stem)}(\s\(\d+\))?$", p.stem)
            ] if trash.exists() else []
            trash_candidate = matches[0] if matches else None
        
        if trash_candidate and trash_candidate.exists():
            candidates.append(RestoreCandidate(
                original_path=original,
                trash_path=trash_candidate,
                size_human=size_human,
                status="found",
            ))
        else:
            candidates.append(RestoreCandidate(
                original_path=original,
                trash_path=None,
                size_human=size_human,
                status="missing",
            ))

    # ── Show plan table ──────────────────────────────────────────────────────────
    found   = [c for c in candidates if c.status == "found"]
    missing = [c for c in candidates if c.status == "missing"]
    exists  = [c for c in candidates if c.status == "exists"]

    table = Table(title=f"Restore Plan — {len(found)} restorable", show_lines=True, expand=True)
    table.add_column("Status", width=8, justify="center")
    table.add_column("Original Path", style="cyan", overflow="fold")
    table.add_column("Size", justify="right", style="green")

    for c in found:
        table.add_row("[green]✓ Found[/]", str(c.original_path), c.size_human)
    for c in exists:
        table.add_row("[yellow]⚠ Exists[/]", str(c.original_path), c.size_human)
    for c in missing:
        table.add_row("[red]✗ Gone[/]",   str(c.original_path), c.size_human)

    console.print(table)

    if missing:
        rprint(f"[dim]{len(missing)} item(s) already permanently deleted (Trash emptied).[/]")
    if exists:
        rprint(f"[dim]{len(exists)} item(s) skipped — file already exists at destination.[/]")

    if not found:
        rprint("[yellow]Nothing to restore — items are no longer in Trash.[/]")
        return

    if not execute:
        rprint(f"\n[dim]Dry-run complete. [bold]{len(found)} item(s)[/] restorable.[/]")
        rprint("[dim]Add [bold]--execute[/] to restore them.[/]")
        return

    # ── Confirm + restore ──────────────────────────────────────────────────────────
    from rich.prompt import Confirm as _Confirm
    confirmed = _Confirm.ask(
        f"\nRestore {len(found)} item(s) to original locations?",
        default=False,
    )
    if not confirmed:
        rprint("[yellow]Aborted.[/]")
        return

    restored = 0
    errors = []
    for c in found:
        try:
            # Ensure parent directory exists
            c.original_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(c.trash_path), str(c.original_path))
            rprint(f"  [green]✓[/] Restored: {c.original_path}")
            restored += 1
        except Exception as e:
            rprint(f"  [red]✗[/] Failed: {c.original_path} — {e}")
            errors.append(str(c.original_path))

    rprint()
    if errors:
        rprint(f"[yellow]{len(errors)} item(s) could not be restored — see above.[/]")
    else:
        rprint(f"[green]✓ {restored} item(s) restored to original locations.[/]")
        rprint("[dim]Tip: Run [bold]localclean smartscan[/] to see the updated state.[/]")


@app.command()
def snapshots(
    ctx: typer.Context,
    execute: bool = typer.Option(
        False, "--execute", "-x",
        help="Actually delete local TM snapshots. Without this, dry-run only.",
    ),
    force: bool = typer.Option(
        False, "--force",
        help="Skip confirmation prompt (for GUI/scripted use).",
    ),
):
    """
    List and delete local Time Machine snapshots from the internal SSD.

    Time Machine creates APFS snapshots locally before each backup.
    These are all marked Purgeable=Yes by macOS — safe to delete.
    Your external Time Machine backup is completely unaffected.

    The first snapshot often has a NOTE: 'This snapshot limits the minimum
    size of APFS Container' — deleting it frees that constraint too.

    [dim]Examples:[/]
        [dim]localclean snapshots              # List + preview[/]
        [dim]localclean snapshots --execute    # Delete all local snapshots[/]
    """
    result = subprocess.run(
        ["tmutil", "listlocalsnapshots", "/"],
        capture_output=True, text=True, timeout=10,
    )

    snapshots_list = [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip().startswith("com.apple.TimeMachine.")
    ]

    console.print(Panel.fit(
        "[bold cyan]localclean snapshots[/] — Local Time Machine Snapshots\n"
        f"Mode: {'[bold red]EXECUTE[/]' if execute else '[bold green]DRY RUN (safe)[/]'}\n"
        "[dim]External backup is never touched.[/]",
        border_style="cyan",
    ))

    if not snapshots_list:
        rprint("[green]No local Time Machine snapshots found.[/]")
        return

    table = Table(show_lines=True, expand=True)
    table.add_column("Snapshot", style="cyan")
    table.add_column("Date", style="dim")
    table.add_column("Purgeable", justify="center")
    for snap in snapshots_list:
        date = snap.replace("com.apple.TimeMachine.", "").replace(".local", "")
        table.add_row(snap, date, "[green]Yes[/]")
    console.print(table)

    rprint(f"\n[bold]{len(snapshots_list)} snapshot(s) found[/] — all purgeable, external backup unaffected.")

    if not execute:
        rprint("[dim]Dry-run complete. Add [bold]--execute[/] to delete.[/]")
        return

    if not force:
        from rich.prompt import Confirm
        confirmed = Confirm.ask(
            f"\nDelete all {len(snapshots_list)} local snapshot(s)?",
            default=False,
        )
        if not confirmed:
            rprint("[yellow]Aborted.[/]")
            return

    freed_total = 0
    errors = []
    for snap in snapshots_list:
        date = snap.replace("com.apple.TimeMachine.", "").replace(".local", "")
        try:
            # Get free space before
            before = shutil.disk_usage("/").free
            del_result = subprocess.run(
                ["tmutil", "deletelocalsnapshots", date],
                capture_output=True, text=True, timeout=60,
            )
            after = shutil.disk_usage("/").free
            freed = max(0, after - before)
            freed_total += freed
            if del_result.returncode == 0:
                rprint(f"  [green]✓[/] Deleted {snap}"
                       + (f" [dim](+{freed // (1024*1024)} MB freed)[/]" if freed > 1024*1024 else ""))
            else:
                err = del_result.stderr.strip() or del_result.stdout.strip()
                rprint(f"  [red]✗[/] {snap}: {err}")
                errors.append(snap)
        except Exception as e:
            rprint(f"  [red]✗[/] {snap}: {e}")
            errors.append(snap)

    rprint()
    if errors:
        rprint(f"[yellow]{len(errors)} snapshot(s) could not be deleted — may need sudo.[/]")
        rprint("[dim]Try: sudo tmutil deletelocalsnapshots <date>[/]")
    else:
        freed_str = f" (~{freed_total // (1024*1024)} MB freed)" if freed_total > 1024*1024 else ""
        rprint(f"[green]✓ All {len(snapshots_list)} snapshot(s) deleted{freed_str}.[/]")
        rprint("[dim]External Time Machine backup is completely unaffected.[/]")

@app.command()
def smartscan(
    ctx: typer.Context,
    execute_p1: bool = typer.Option(
        False, "--execute-p1", "-1",
        help="Automatically execute all Priority 1 findings after the scan.",
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v",
        help="Show per-scanner progress during scan.",
    ),
    as_json: bool = typer.Option(
        False, "--json",
        help="Output findings as JSON (used by dashboard GUI).",
    ),
):
    """
    One-command priority overview of your entire Mac.

    Runs all localclean scanners in parallel and presents a single ranked
    dashboard grouped into three tiers:

      [bold red]P1[/] — Act now (high value, zero risk)
      [bold yellow]P2[/] — Worth doing (moderate value, review first)
      [dim]P3[/] — System info (awareness only)

    [bold]Examples:[/]
        [dim]localclean smartscan              # Full scan + dashboard (safe)[/]
        [dim]localclean smartscan --execute-p1 # Scan + auto-execute P1 items[/]
    """
    from localclean.smartscan import run_smartscan, display_smartscan, execute_p1 as run_p1
    from localclean.categories.dev_tools import scan_dev_tools
    import json as _json

    if as_json:
        # Redirect stdout to stderr FIRST — before any scanning
        # This ensures any Rich output that slips through goes to stderr not stdout
        import sys as _sys, json as _json, subprocess as _sp, re as _re
        real_stdout = _sys.stdout
        _sys.stdout = _sys.stderr
        try:
            findings = run_smartscan(quiet=True)
            lm_models = []
            try:
                dev_result = scan_dev_tools(quiet=True)
                lm_models = [{"name": n, "size": s} for n, s in dev_result.lm_studio_models]
            except Exception:
                pass
            health_score = 0
            try:
                from localclean.core.health import compute_health
                health_score = compute_health().score
            except Exception:
                pass
            agents = []
            try:
                from localclean.maintenance.agents import serialize_user_agents
                agents = serialize_user_agents()
            except Exception:
                pass
            apps = []
            try:
                from localclean.uninstaller import list_installed_apps
                apps = list_installed_apps()
            except Exception:
                pass
            history_rows = []
            try:
                from localclean.core.history import read_history
                history_rows = read_history(12)
            except Exception:
                pass
            privacy_targets = []
            try:
                from localclean.categories.privacy import collect_privacy_targets
                privacy_targets = [
                    {
                        "key": t.key,
                        "label": t.label,
                        "group": t.group,
                        "size_bytes": t.size_bytes,
                        "note": t.note,
                    }
                    for t in collect_privacy_targets(include_browsers=True)
                ]
            except Exception:
                pass
            protect_hits = []
            try:
                from localclean.protect import scan_threats
                pr = scan_threats()
                protect_hits = [
                    {
                        "title": h.title,
                        "kind": h.kind,
                        "size_bytes": h.size_bytes,
                        "note": h.note,
                        "trashable": h.trashable,
                        "needs_admin": h.needs_admin,
                        "path": str(h.path) if h.path else "",
                    }
                    for h in pr.hits
                ]
            except Exception:
                pass
            space_hidden = []
            try:
                from localclean.categories.space import hidden_space_targets
                space_hidden = [
                    {
                        "label": f.label,
                        "size_bytes": f.size_bytes,
                        "note": f.note,
                        "key": f.key,
                    }
                    for f in hidden_space_targets()
                ]
            except Exception:
                pass
            large_files = []
            try:
                from localclean.categories.large_files import scan_large_files
                lr = scan_large_files(
                    min_size_mb=100, min_age_days=30,
                    include_volumes=False, max_hits=40,
                )
                large_files = [
                    {
                        "path": str(h.path),
                        "size_bytes": h.size_bytes,
                        "age_days": h.age_days,
                    }
                    for h in lr.hits
                ]
            except Exception:
                pass
        finally:
            _sys.stdout = real_stdout  # Restore stdout

        payload = {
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
                if "lm studio" not in f.title.lower()
            ],
            "health": {"score": health_score},
            "lm_models": lm_models,
            "agents": agents,
            "apps": apps,
            "large_files": large_files,
            "history": history_rows,
            "privacy": privacy_targets,
            "protect": protect_hits,
            "space_hidden": space_hidden,
        }
        print(_json.dumps(payload))
        return

    findings = run_smartscan(verbose=verbose)

    console.print(
        Panel.fit(
            "[bold cyan]localclean smartscan[/] — Full System Priority Overview\n"
            "[dim]All scanners run in parallel. Priority 1 = act now. Priority 2 = worth doing.[/]",
            border_style="cyan",
        )
    )

    rprint("\n[bold]Results:[/]\n")
    display_smartscan(findings)

    p1_items = [f for f in findings if f.priority.value == 1]
    p2_items = [f for f in findings if f.priority.value == 2]

    if not p1_items and not p2_items:
        return

    if execute_p1:
        run_p1(findings)
    else:
        p1_auto = [f for f in p1_items if f.auto_executable]
        if p1_auto:
            rprint(
                f"\n[dim]Tip: [bold]localclean smartscan --execute-p1[/] will auto-run "
                f"{len(p1_auto)} safe P1 item(s) for you.[/]"
            )


if __name__ == "__main__":
    app()
