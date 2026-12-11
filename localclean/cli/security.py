"""Security and privacy commands."""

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


def privacy(
    ctx: typer.Context,
    execute: bool = typer.Option(False, "--execute", "-x", help="Move selected privacy data to Trash."),
    browsers: bool = typer.Option(
        False, "--browsers",
        help="Include Safari/Chrome/Brave/Edge/Arc/Firefox cookies and history (logs you out).",
    ),
    force: bool = typer.Option(False, "--force", help="Skip confirmation (GUI). Requires --execute."),
    net: bool = typer.Option(
        False, "--net",
        help="Network watch instead: new destinations, top senders, sending while idle. Read-only.",
    ),
):
    """
    Privacy sweep — Recent Items lists, saved window state, clipboard.

    Default is the SAFE group only. Add --browsers to clear cookies/history
    (you will be signed out of websites). Dry-run until --execute.

    --net shows which apps talk to the internet instead (nothing is cleared).
    """
    if net:
        _privacy_net()
        return
    from localclean.categories.privacy import (
        build_privacy_plan, clear_clipboard, collect_privacy_targets,
    )
    from localclean.core.executor import execute_trash_plan
    from localclean.core.machine import human_bytes

    targets = collect_privacy_targets(include_browsers=True)
    open_browsers = {t.key for t in targets if t.running}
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
        running=open_browsers,
    )
    skipped = [t.label for t in shown if t.running or t.blocked]
    if skipped:
        rprint(f"[yellow]Skipped (open or not accessible): {', '.join(skipped)}[/]")
    if plan:
        execute_trash_plan(plan, dry_run=False, task_name="privacy", force=True)
    else:
        rprint("[dim]Nothing to move to the Trash.[/]")
    clip = clear_clipboard()
    rprint(f"[green]{clip}[/]")


def _privacy_net() -> None:
    """`privacy --net`: three answers from the network watch. Read-only."""
    from datetime import datetime
    from rich.markup import escape
    from localclean.core import netwatch

    def when(t: float) -> str:
        d = datetime.fromtimestamp(t)
        return d.strftime("%H:%M") if d.date() == datetime.now().date() else d.strftime("%d %b %H:%M")

    rep, error = netwatch.look()

    head = "[bold cyan]localclean privacy --net[/] — Network watch (read-only)"
    if rep.watching_since is not None:
        head += (f"\nWatching since {when(rep.watching_since)}  ·  last sample "
                 f"{when(rep.last_sample) if rep.last_sample else '—'}  ·  "
                 f"last 24 h covered: {rep.hours_covered:.0f} h")
    console.print(Panel.fit(head, border_style="cyan"))

    if error:
        rprint(f"[yellow]Couldn't take a sample: {escape(error)}[/]")
    if rep.watching_since is None:
        rprint("Nothing recorded yet. The menu bar takes a sample every 15 minutes "
               "while it runs; run this again later.")
        return
    if rep.learning_until:
        rprint(f"[dim]Learning what's normal until {when(rep.learning_until)}. "
               "New destinations are reported after that.[/]")

    rprint("\n[bold]New destinations since you last looked[/]")
    if rep.new:
        t = Table(expand=True)
        t.add_column("App", style="cyan")
        t.add_column("Destination")
        t.add_column("First seen", style="dim")
        for app, dest, ts in rep.new:
            t.add_row(escape(app), escape(dest), when(ts))
        console.print(t)
    else:
        rprint("[green]None.[/]")

    rprint("\n[bold]Top senders, last 24 h[/]")
    if rep.top:
        t = Table(expand=True)
        t.add_column("App", style="cyan")
        t.add_column("Sent", justify="right", style="yellow")
        t.add_column("Received", justify="right", style="dim")
        for app, sent, received in rep.top:
            t.add_row(escape(app), human_bytes(sent), human_bytes(received))
        console.print(t)
    else:
        rprint("[dim]No traffic recorded yet (needs two samples).[/]")

    rprint(f"\n[bold]Sending while the Mac was idle[/] [dim](over 1 MB in a window with no keyboard or mouse use)[/]")
    if rep.idle:
        t = Table(expand=True)
        t.add_column("App", style="cyan")
        t.add_column("Sent while idle", justify="right", style="yellow")
        t.add_column("Windows", justify="right", style="dim")
        for app, sent, windows in rep.idle:
            t.add_row(escape(app), human_bytes(sent), str(windows))
        console.print(t)
    else:
        rprint("[green]None.[/]")

    rprint("\n[dim]Destinations come from reverse DNS (the server's name), grouped by domain. "
           "Without sudo only your own apps' connections are visible; system services "
           "still count in the totals. Nothing is blocked and nothing leaves this Mac.[/]")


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
