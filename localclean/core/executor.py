"""
Safe Execution Engine for localclean.

This is the core that makes real (but safe) deletions possible.

Design goals:
- Everything is planned first
- Dry-run is the default and first-class
- All deletions go through send2trash (recoverable)
- Detailed per-item logging
- Automatic generation of timestamped JSON + Markdown reports
- Strong user confirmation gates for anything destructive
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from send2trash import send2trash
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import print as rprint

from localclean.core.report import CleanupReport

console = Console()


@dataclass
class TrashItem:
    """Represents a single item we intend to (or did) move to Trash."""
    path: Path
    size_bytes: int
    category: str
    reason: str = ""
    original_location: str = ""  # human friendly
    trash_path: Optional[Path] = None  # where it landed in the Trash, if known


@dataclass
class ExecutionResult:
    plan: List[TrashItem]
    executed: bool
    items_moved: int = 0
    total_bytes_moved: int = 0
    errors: List[str] = None
    report_path: Optional[Path] = None

    def __post_init__(self):
        if self.errors is None:
            self.errors = []


def human_size(num_bytes: int) -> str:
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if num_bytes < 1024.0:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} PB"


TRASH_DIR = Path.home() / ".Trash"


def _trash_entries() -> set:
    try:
        return set(os.listdir(TRASH_DIR))
    except OSError:
        return set()


def trash_and_locate(path: Path) -> Optional[Path]:
    """Move `path` to the Trash with send2trash and return where it landed.

    send2trash doesn't say where an item ends up, and the Trash renames
    clashes ("LM Studio" becomes "LM Studio 2"). So we look at the Trash
    before and after: exactly one new entry is our item. Anything else
    (another volume's Trash, something else trashed at the same moment,
    no permission to list the Trash) returns None, and `undo` falls back
    to its careful name-matching rules.
    """
    before = _trash_entries()
    send2trash(str(path))
    new = _trash_entries() - before
    return TRASH_DIR / new.pop() if len(new) == 1 else None


def _get_report_dir() -> Path:
    """Returns ~/localclean/reports and ensures it exists."""
    report_dir = Path.home() / "localclean" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    return report_dir


def generate_detailed_report(
    result: ExecutionResult,
    task_name: str = "cleanup",
    base_name: str = "",
) -> Path:
    """Generate both JSON and human-readable Markdown report.

    `base_name` rewrites an existing report (see record_moves).
    """
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    report_dir = _get_report_dir()

    # Task names can contain an app's own name, which may hold "/" or "..".
    safe_task = re.sub(r"[^\w.-]+", "_", task_name)
    base_name = base_name or f"{timestamp}_{safe_task}"
    json_path = report_dir / f"{base_name}.json"
    md_path = report_dir / f"{base_name}.md"

    report_data = {
        "timestamp": timestamp,
        "task": task_name,
        "executed": result.executed,
        "summary": {
            "items_moved": result.items_moved,
            "total_bytes_moved": result.total_bytes_moved,
            "total_size_human": human_size(result.total_bytes_moved),
        },
        "items": [
            {
                "path": str(item.path),
                "size_bytes": item.size_bytes,
                "size_human": human_size(item.size_bytes),
                "category": item.category,
                "reason": item.reason,
                "trash_path": str(item.trash_path) if item.trash_path else None,
            }
            for item in result.plan
        ],
        "errors": result.errors,
    }

    # Write JSON
    with open(json_path, "w") as f:
        json.dump(report_data, f, indent=2, default=str)

    # Write nice Markdown report
    md_lines = [
        f"# localclean Report — {timestamp}",
        "",
        f"**Task:** {task_name}",
        f"**Executed:** {'Yes' if result.executed else 'No (dry-run)'}",
        "",
        "## Summary",
        "",
        f"- **Items moved to Trash:** {result.items_moved}",
        f"- **Total space reclaimed (estimated):** {human_size(result.total_bytes_moved)}",
        "",
        "## Items Processed",
        "",
    ]

    if result.plan:
        md_lines.append("| Path | Size | Category | Reason |")
        md_lines.append("|------|------|----------|--------|")
        for item in result.plan:
            safe_path = str(item.path).replace("|", "\\|")
            md_lines.append(
                f"| `{safe_path}` | {human_size(item.size_bytes)} | {item.category} | {item.reason} |"
            )
    else:
        md_lines.append("_No items were processed._")

    if result.errors:
        md_lines.extend(["", "## Errors", ""])
        for err in result.errors:
            md_lines.append(f"- {err}")

    md_lines.extend([
        "",
        "---",
        "",
        "*All deletions (when executed) were performed using `send2trash` and are recoverable from the Trash.*",
        "",
        f"Report generated by localclean at {datetime.now().isoformat()}",
    ])

    with open(md_path, "w") as f:
        f.write("\n".join(md_lines))

    # Also write a small pointer file for convenience
    latest = report_dir / "latest.txt"
    latest.write_text(str(md_path))

    return md_path


def record_moves(items: List[TrashItem], task_name: str,
                 result: Optional[ExecutionResult] = None) -> ExecutionResult:
    """Write items moved some other way (the admin password dialog) into a report.

    With `result`, they are added to that cleanup's own report, so one `undo`
    covers the whole cleanup instead of only its last part.
    """
    result = result or ExecutionResult(plan=[], executed=True)
    result.plan = list(result.plan) + list(items)
    result.items_moved += len(items)
    result.total_bytes_moved += sum(i.size_bytes for i in items)
    base = result.report_path.stem if result.report_path else ""
    result.report_path = generate_detailed_report(result, task_name=task_name, base_name=base)
    return result


def preview_plan(items: List[TrashItem], title: str = "Cleanup Plan") -> None:
    """Show a nice Rich table of what will be trashed."""
    if not items:
        rprint("[yellow]Nothing to clean in this plan.[/]")
        return

    total = sum(i.size_bytes for i in items)

    table = Table(title=f"{title} — {len(items)} items, ~{human_size(total)}", show_lines=False)
    table.add_column("Path", style="cyan", overflow="fold")
    table.add_column("Size", justify="right", style="yellow")
    table.add_column("Category")
    table.add_column("Reason", style="dim")

    for item in items[:50]:  # Cap display for very large plans
        table.add_row(
            str(item.path),
            human_size(item.size_bytes),
            item.category,
            item.reason[:60] + ("..." if len(item.reason) > 60 else ""),
        )

    if len(items) > 50:
        table.add_row("...", f"+ {len(items)-50} more items", "", "")

    console.print(table)
    rprint(f"\n[bold]Total to be moved to Trash:[/] [green]{human_size(total)}[/]")


def execute_trash_plan(
    items: List[TrashItem],
    dry_run: bool = True,
    task_name: str = "cleanup",
    force: bool = False,
) -> ExecutionResult:
    """
    Core function: either simulate or actually move items to Trash using send2trash.
    Always generates a report.
    """
    result = ExecutionResult(plan=items, executed=not dry_run)

    if not items:
        report_path = generate_detailed_report(result, task_name=task_name)
        result.report_path = report_path
        return result

    if dry_run:
        preview_plan(items, title=f"DRY RUN — {task_name}")
        rprint("\n[yellow]This was a dry run. Nothing was deleted.[/]")
        report_path = generate_detailed_report(result, task_name=task_name)
        result.report_path = report_path
        return result

    # === REAL EXECUTION ===
    if not force:
        preview_plan(items, title=f"ABOUT TO EXECUTE — {task_name}")
        console.print(
            Panel(
                "[bold red]REAL EXECUTION[/]\n\n"
                "Items will be moved to your Trash using send2trash.\n"
                "You can recover them from Trash for the next ~30 days.\n\n"
                "A detailed report will be saved automatically.",
                border_style="red",
                title="WARNING",
            )
        )
        from rich.prompt import Confirm
        confirmed = Confirm.ask("Move these items to Trash now?", default=False)
        if not confirmed:
            rprint("[yellow]Aborted by user. Nothing was deleted.[/]")
            result.executed = False
            report_path = generate_detailed_report(result, task_name=task_name)
            result.report_path = report_path
            return result

    moved = 0
    bytes_moved = 0
    errors = []

    for item in items:
        try:
            if item.path.exists():
                item.trash_path = trash_and_locate(item.path)
                moved += 1
                bytes_moved += item.size_bytes
                rprint(f"[green]✓[/] Trashed: {item.path} ({human_size(item.size_bytes)})")
            else:
                errors.append(f"Path no longer exists: {item.path}")
        except Exception as e:
            errors.append(f"Failed to trash {item.path}: {e}")

    result.items_moved = moved
    result.total_bytes_moved = bytes_moved
    result.errors = errors
    result.executed = True

    report_path = generate_detailed_report(result, task_name=task_name)
    result.report_path = report_path

    console.print(
        Panel(
            f"Moved {moved} items to Trash\n"
            f"Reclaimed approximately {human_size(bytes_moved)}\n\n"
            f"Full report saved to:\n[cyan]{report_path}[/]",
            title="Cleanup Complete",
            border_style="green",
        )
    )

    return result
