"""Shared by every command module: the console and the loaded config."""

from __future__ import annotations

import typer
from rich.console import Console

from localclean.core.config import AppConfig, resolve_config

console = Console()


def _app_config(ctx: typer.Context) -> AppConfig:
    return (ctx.obj or {}).get("app_config") or resolve_config(None)
