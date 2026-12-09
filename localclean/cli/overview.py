"""Overview commands: quick status, full check, setup check, SmartScan, history."""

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


def health(ctx: typer.Context):
    """Old name for `check` — kept so existing habits and scripts still work."""
    check(ctx)


def diagnostics(ctx: typer.Context):
    """Old name for `check` — kept so existing habits and scripts still work."""
    check(ctx)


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
