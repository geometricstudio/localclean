"""
Dev Tool Caches — app-specific cleanup for developer tools.

Scans for known cache locations from Homebrew, Node/npm, Python/pip,
Cursor, and LM Studio. Each tool gets precise handling:

  Homebrew  — native `brew cleanup --prune=all` (safest approach)
  npm       — native `npm cache clean --force`
  pip       — send2trash on ~/Library/Caches/pip
  Cursor    — send2trash on Electron cache folders
  LM Studio — INFO ONLY. Models are never touched automatically.
              Surfaces model sizes so you can review in LM Studio UI.

Safety model
------------
- Native commands used where available (brew, npm) — more reliable than
  manually deleting their internal structures
- send2trash for simple cache folders (pip, Cursor)
- LM Studio models: display only, zero automated action, ever
- Dry-run by default
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional

from rich.console import Console
from rich.table import Table
from rich import print as rprint

console = Console()


# ── Size helper ─────────────────────────────────────────────────────────────

def _du(path: Path) -> int:
    """Fast APFS-aware size via du -sk."""
    if not path.exists():
        return 0
    try:
        result = subprocess.run(
            ["du", "-sk", str(path)],
            capture_output=True, text=True, timeout=20,
        )
        if result.stdout:
            return int(result.stdout.split()[0]) * 1024
    except Exception:
        pass
    return 0


def _human_size(num_bytes: int) -> str:
    for unit in ["B", "KB", "MB", "GB"]:
        if num_bytes < 1024.0:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


# ── Data models ─────────────────────────────────────────────────────────────

@dataclass
class DevCacheTarget:
    """A single clearable cache location for a dev tool."""
    tool: str
    label: str
    path: Optional[Path]            # None if using native command
    size_bytes: int
    method: str                     # "trash", "native", "info"
    native_command: str = ""        # shown and run for method="native"
    note: str = ""
    safe: bool = True


@dataclass
class DevScanResult:
    """Full result of a dev tools scan."""
    targets: List[DevCacheTarget] = field(default_factory=list)
    lm_studio_models: List[tuple] = field(default_factory=list)  # (name, size_bytes)

    @property
    def total_clearable(self) -> int:
        return sum(t.size_bytes for t in self.targets if t.method != "info")

    @property
    def lm_studio_total(self) -> int:
        return sum(size for _, size in self.lm_studio_models)


# ── Scanners ─────────────────────────────────────────────────────────────────

def _scan_homebrew() -> List[DevCacheTarget]:
    targets = []
    brew_cache = Path.home() / "Library" / "Caches" / "Homebrew"
    size = _du(brew_cache)
    if size > 0:
        targets.append(DevCacheTarget(
            tool="Homebrew",
            label="Download cache (old bottles & casks)",
            path=brew_cache,
            size_bytes=size,
            method="native",
            native_command="brew cleanup --prune=all",
            note="Removes all cached downloads older than 0 days. Redownloads if needed.",
        ))
    return targets


def _scan_npm() -> List[DevCacheTarget]:
    targets = []
    npm_cache = Path.home() / ".npm"
    size = _du(npm_cache)
    if size > 0:
        targets.append(DevCacheTarget(
            tool="Node / npm",
            label="npm package cache (~/.npm)",
            path=npm_cache,
            size_bytes=size,
            method="native",
            native_command="npm cache clean --force",
            note="Redownloads packages on next npm install.",
        ))
    return targets


def _scan_pip() -> List[DevCacheTarget]:
    targets = []
    pip_paths = [
        Path.home() / "Library" / "Caches" / "pip",
        Path.home() / ".cache" / "pip",
    ]
    for p in pip_paths:
        size = _du(p)
        if size > 0:
            targets.append(DevCacheTarget(
                tool="Python / pip",
                label=f"pip download cache ({p})",
                path=p,
                size_bytes=size,
                method="trash",
                note="Redownloads packages on next pip install.",
            ))
    return targets


def _scan_vscode() -> List[DevCacheTarget]:
    targets = []
    vscode_paths = [
        (Path.home() / "Library" / "Application Support" / "Code" / "Cache", "App cache"),
        (Path.home() / "Library" / "Application Support" / "Code" / "CachedData", "Extension metadata cache"),
        (Path.home() / "Library" / "Application Support" / "Code" / "CachedExtensionVSIXs", "Downloaded extensions"),
        (Path.home() / "Library" / "Application Support" / "Code" / "Code Cache", "Code cache (V8)"),
        (Path.home() / "Library" / "Caches" / "com.microsoft.VSCode", "VSCode system cache"),
    ]
    for path, label in vscode_paths:
        size = _du(path)
        if size > 5 * 1024:  # >5 KB
            targets.append(DevCacheTarget(
                tool="VSCode",
                label=label,
                path=path,
                size_bytes=size,
                method="trash",
                note="Cache — rebuilds on next launch.",
            ))
    return targets


def _scan_cursor() -> List[DevCacheTarget]:
    targets = []
    cursor_paths = [
        (Path.home() / "Library" / "Application Support" / "Cursor" / "Cache", "App cache"),
        (Path.home() / "Library" / "Application Support" / "Cursor" / "CachedData", "Extension metadata cache (HUGE)"),
        (Path.home() / "Library" / "Application Support" / "Cursor" / "CachedExtensionVSIXs", "Downloaded extensions"),
        (Path.home() / "Library" / "Application Support" / "Cursor" / "Code Cache", "Code cache (V8)"),
        (Path.home() / "Library" / "Application Support" / "Cursor" / "GPUCache", "GPU cache"),
        (Path.home() / "Library" / "Caches" / "Cursor", "Cursor system cache"),
    ]
    for path, label in cursor_paths:
        size = _du(path)
        if size > 5 * 1024:  # >5 KB
            targets.append(DevCacheTarget(
                tool="Cursor IDE",
                label=label,
                path=path,
                size_bytes=size,
                method="trash",
                note="Electron/extension cache — rebuilds on next launch.",
            ))
    return targets


def _scan_lm_studio() -> tuple:
    """
    Scan LM Studio models + inference caches.
    Returns (models_list, inference_cache_target).
    
    Models: info only, never cleared.
    Inference cache (~/.cache/outlines): CLEARABLE but user should review first.
    """
    models: List[tuple] = []
    models_dir = Path.home() / ".lmstudio" / "models"
    if models_dir.exists():
        # Each vendor is a subfolder, each model within that
        for vendor_dir in sorted(models_dir.iterdir()):
            if not vendor_dir.is_dir():
                continue
            for model_dir in sorted(vendor_dir.iterdir()):
                if not model_dir.is_dir():
                    continue
                size = _du(model_dir)
                if size > 0:
                    name = f"{vendor_dir.name}/{model_dir.name}"
                    models.append((name, size))

    models = sorted(models, key=lambda x: -x[1])  # largest first

    # Inference cache — results of model computation, safe to clear
    inference_cache = Path.home() / ".cache" / "outlines"
    inference_size = _du(inference_cache) if inference_cache.exists() else 0

    inference_target = None
    if inference_size > 10 * 1024 * 1024:  # >10 MB
        inference_target = DevCacheTarget(
            tool="LM Studio",
            label="Inference cache (~/.cache/outlines)",
            path=inference_cache,
            size_bytes=inference_size,
            method="trash",
            note="Model computation results. Regenerated on next inference.",
        )

    return models, inference_target


# ── Orchestrator ─────────────────────────────────────────────────────────────

# Apps already covered by dedicated scanners — skip in generic sweep
_ELECTRON_SKIP = {
    "cursor", "code",       # handled by _scan_cursor / _scan_vscode
    "lm studio",            # handled by _scan_lm_studio
    "adguardsafariapp",     # Safari extension helper, not a real Electron app
    "adguard for safari",   # same family
}

# Cache subfolder names that are safe to clear for ANY Electron app
_ELECTRON_CACHE_DIRS = [
    "Cache",
    "Code Cache",
    "GPUCache",
    "DawnCache",   # WebGPU cache (newer Electron)
    "CachedData",  # Extension/plugin metadata
]


def _scan_electron_apps() -> List[DevCacheTarget]:
    """Generic Electron app cache scanner.

    Detects Electron apps by fingerprint (presence of Cache + Code Cache
    inside ~/Library/Application Support/<AppName>/) and returns clearable
    targets for each one found, skipping apps already covered by dedicated
    scanners (Cursor, VSCode).

    Electron apps all produce identical cache structures because they embed
    the same Chromium engine. Every cache folder rebuilds automatically on
    next launch — identical behaviour to browser caches.
    """
    targets: List[DevCacheTarget] = []
    app_support = Path.home() / "Library" / "Application Support"

    if not app_support.exists():
        return targets

    for app_dir in sorted(app_support.iterdir()):
        if not app_dir.is_dir():
            continue

        # Skip already-covered apps
        if app_dir.name.lower() in _ELECTRON_SKIP:
            continue

        # Electron fingerprint: must have BOTH Cache AND Code Cache
        has_cache      = (app_dir / "Cache").exists()
        has_code_cache = (app_dir / "Code Cache").exists()
        if not (has_cache and has_code_cache):
            continue

        # Found an Electron app — measure all clearable subfolders
        for subdir_name in _ELECTRON_CACHE_DIRS:
            subdir = app_dir / subdir_name
            if subdir.exists():
                size = _du(subdir)
                if size > 512 * 1024:  # skip trivially small (<512 KB)
                    targets.append(DevCacheTarget(
                        tool=app_dir.name,
                        label=subdir_name,
                        path=subdir,
                        size_bytes=size,
                        method="trash",
                        note="Electron cache — rebuilds on next launch.",
                    ))

    return targets


def scan_dev_tools(
    quiet: bool = False,
    excludes: Optional[Iterable[str]] = None,
) -> DevScanResult:
    """Scan all known dev tool cache locations.

    Targets whose path matches `excludes` (the user's [global_excludes]
    globs) are dropped from the plan so preview and execute agree.
    Native-command targets (brew, npm) are skipped the same way when
    their cache path matches — we will not run a cleanup that would
    empty an excluded folder.
    """
    from localclean.core.scanner import _matches_exclude

    result = DevScanResult()

    def _run():
        result.targets.extend(_scan_homebrew())
        result.targets.extend(_scan_npm())
        result.targets.extend(_scan_pip())
        result.targets.extend(_scan_vscode())
        result.targets.extend(_scan_cursor())
        result.targets.extend(_scan_electron_apps())
        
        # LM Studio: separate because models are info-only, inference cache is clearable
        models, inference_target = _scan_lm_studio()
        result.lm_studio_models = models
        if inference_target:
            result.targets.append(inference_target)

        if excludes:
            result.targets = [
                t for t in result.targets
                if t.path is None or not _matches_exclude(t.path, excludes)
            ]
        
        result.targets.sort(key=lambda t: -t.size_bytes)

    if quiet:
        _run()
    else:
        with console.status("[cyan]Scanning dev tool caches...[/]", spinner="dots"):
            _run()

    return result


# ── Display ──────────────────────────────────────────────────────────────────

def display_dev_scan(result: DevScanResult) -> None:
    """Show dev tool scan results."""

    if not result.targets and not result.lm_studio_models:
        rprint("[green]No dev tool caches found.[/]")
        return

    # Clearable caches table
    if result.targets:
        table = Table(
            title=f"Dev Tool Caches — {_human_size(result.total_clearable)} clearable",
            show_lines=True,
            expand=True,
        )
        table.add_column("Tool", style="cyan")
        table.add_column("Cache", style="bold")
        table.add_column("Size", justify="right", style="green")
        table.add_column("Method", style="dim")
        table.add_column("Note", style="dim")

        for t in result.targets:
            method_label = {
                "trash": "→ Trash (recoverable)",
                "native": f"→ {t.native_command.split()[0] if t.native_command else 'native'} (native)",
                "info": "info only",
            }.get(t.method, t.method)

            table.add_row(
                t.tool,
                t.label,
                _human_size(t.size_bytes),
                method_label,
                t.note,
            )
        console.print(table)

    # LM Studio models — info panel, never actionable
    if result.lm_studio_models:
        console.print()
        rprint(f"[bold yellow]⚠ LM Studio Models — {_human_size(result.lm_studio_total)} total[/]")
        rprint("[dim]These are never touched automatically. Review in LM Studio → My Models.[/]\n")

        model_table = Table(show_lines=False, expand=False)
        model_table.add_column("Model", style="cyan")
        model_table.add_column("Size", justify="right", style="yellow")

        for name, size in result.lm_studio_models:
            model_table.add_row(name, _human_size(size))

        model_table.add_row(
            "[bold]TOTAL[/]",
            f"[bold]{_human_size(result.lm_studio_total)}[/]",
        )
        console.print(model_table)
        rprint("\n[dim]To free space: open LM Studio → My Models → delete models you no longer use.[/]")


# ── Executor ─────────────────────────────────────────────────────────────────

def execute_dev_cleanup(
    targets: List[DevCacheTarget],
    dry_run: bool = True,
    excludes: Optional[Iterable[str]] = None,
) -> None:
    """
    Execute dev tool cache cleanup.

    Native commands (brew, npm) are run via subprocess.
    Trash targets use send2trash.
    """
    if dry_run:
        rprint(f"\n[bold yellow]DRY RUN — nothing will be changed.[/]")
        rprint(f"Would clean {len(targets)} cache location(s): "
               f"{_human_size(sum(t.size_bytes for t in targets))}")
        return

    try:
        from send2trash import send2trash
    except ImportError:
        rprint("[red]send2trash not installed. Run: pip install send2trash[/]")
        return

    from localclean.core.scanner import _matches_exclude

    if excludes:
        targets = [
            t for t in targets
            if t.path is None or not _matches_exclude(t.path, excludes)
        ]

    total_freed = 0

    for t in targets:
        rprint(f"\n[bold]→ {t.tool}[/] — {t.label}")

        if t.method == "native":
            # Run the native cleanup command
            rprint(f"  [dim]Running: {t.native_command}[/]")
            try:
                result = subprocess.run(
                    t.native_command.split(),
                    capture_output=False,  # show output directly
                    timeout=120,
                )
                if result.returncode == 0:
                    rprint(f"  [green]✓ Done[/]")
                    total_freed += t.size_bytes
                else:
                    rprint(f"  [yellow]⚠ Completed with warnings[/]")
            except Exception as e:
                rprint(f"  [red]✗ Failed: {e}[/]")

        elif t.method == "trash" and t.path:
            try:
                send2trash(str(t.path))
                rprint(f"  [green]✓ Moved to Trash ({_human_size(t.size_bytes)})[/]")
                total_freed += t.size_bytes
            except Exception as e:
                rprint(f"  [red]✗ Failed: {e}[/]")

    console.print()
    rprint(f"[bold]Dev cleanup complete.[/] Freed approximately [green]{_human_size(total_freed)}[/]")
    if any(t.method == "trash" for t in targets):
        rprint("[dim]Trashed items recoverable for ~30 days.[/]")
