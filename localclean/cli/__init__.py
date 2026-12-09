"""
localclean CLI - Privacy-first local macOS cleaner.

This file is the table of contents: it creates the app and registers every
command, in the order `localclean --help` lists them. The commands
themselves live in overview.py, cleanup.py, system.py and security.py.

Usage:
    localclean scan
    localclean clean --category user_caches --execute
    localclean status
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich import print as rprint

from localclean import __version__
from localclean.cli import cleanup, overview, security, system
from localclean.cli._common import _app_config, console  # noqa: F401  (kept for older imports)
from localclean.core.config import resolve_config

app = typer.Typer(
    name="localclean",
    help="Privacy-first, fully local macOS maintenance tool. Dry-run by default. Everything goes to Trash.",
    add_completion=False,
    rich_markup_mode="rich",
)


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



# ── Commands, in --help order ────────────────────────────────────────────────
app.command()(cleanup.scan)
app.command()(cleanup.clean)
app.command()(overview.status)
app.command()(overview.doctor)
app.command()(system.maintain)
app.command(hidden=True)(overview.health)
app.command(hidden=True)(overview.diagnostics)
app.command()(system.smooth)
app.command()(overview.check)
app.command()(system.memory)
app.command()(security.privacy)
app.command()(security.protect)
app.command()(security.updates)
app.command()(system.space)
app.command("history")(overview.history_cmd)
app.command()(cleanup.large)
app.command()(system.agents)
app.command()(system.uninstall)
app.command()(cleanup.ubinary)
app.command()(cleanup.languages)
app.command()(cleanup.devclean)
app.command()(cleanup.undo)
app.command()(cleanup.snapshots)
app.command()(overview.smartscan)
