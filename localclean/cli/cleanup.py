"""Cleanup commands: everything that finds or removes files, plus undo."""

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
