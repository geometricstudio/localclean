"""
Language Files cleanup for macOS.

Every .app bundle ships with translations for 30+ languages.
On a UK English Mac, only a handful are ever used. The rest —
French, Japanese, German, Arabic, Korean, and 25+ more — sit
inside every app's Resources folder consuming space silently.

This module finds those unused .lproj folders, estimates savings,
and removes them safely using send2trash (recoverable from Trash).

Safety model
------------
- Dry-run by default
- Languages to KEEP are fully configurable (defaults to English + Base)
- App Store apps are ALWAYS skipped (send2trash inside them breaks updates)
- SIP-protected paths are ALWAYS skipped
- Deletions go through send2trash — recoverable for ~30 days
- Full JSON + Markdown report saved to ~/localclean/reports/

What we target
--------------
- App.app/Contents/Resources/*.lproj   (main translations — highest value)
- App.app/Contents/Frameworks/*/Resources/*.lproj  (bundled framework translations)

What we keep
------------
- en, en_GB, en_US, en_AU, en-GB, en-US, Base, English (configurable)
- Base.lproj is ALWAYS kept (contains required UI structure, not just translations)

What we skip
------------
- App Store apps (_MASReceipt present)
- SIP-protected system paths
- Base.lproj is always kept regardless of keep list
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Set

from rich.console import Console
from rich.table import Table
from rich.progress import track
from rich import print as rprint

console = Console()


# ── Constants ──────────────────────────────────────────────────────────────

SEARCH_ROOTS: List[str] = [
    "/Applications",
    str(Path.home() / "Applications"),
]

SIP_PROTECTED_PREFIXES = (
    "/System", "/usr", "/bin", "/sbin", "/Library/Apple",
)

# Languages to keep by default — extend this if you use other languages
DEFAULT_KEEP_LANGUAGES: Set[str] = {
    "en",
    "en_GB",
    "en_US",
    "en_AU",
    "en-GB",
    "en-US",
    "en-AU",
    "English",   # older app format
    "Base",      # ALWAYS kept — contains required UI resources
}

# Base is structurally required — never remove regardless of settings
ALWAYS_KEEP = {"Base"}


# ── Data models ────────────────────────────────────────────────────────────

@dataclass
class LprojCandidate:
    """A single .lproj folder that can be removed."""
    app_name: str
    app_path: Path
    lproj_path: Path
    language: str        # e.g. "fr", "ja", "de"
    size_bytes: int
    is_framework: bool = False  # True if inside a bundled framework


@dataclass
class RemovalResult:
    """Outcome for a single .lproj removal."""
    candidate: LprojCandidate
    success: bool
    bytes_freed: int = 0
    error: str = ""
    skipped: bool = False
    skip_reason: str = ""


@dataclass
class LanguageScanResult:
    """Aggregated scan result."""
    candidates: List[LprojCandidate] = field(default_factory=list)
    skipped_app_store: int = 0
    skipped_protected: int = 0
    skipped_mac_locked: int = 0
    errors: List[str] = field(default_factory=list)

    @property
    def total_size(self) -> int:
        return sum(c.size_bytes for c in self.candidates)

    @property
    def app_count(self) -> int:
        return len({c.app_name for c in self.candidates})

    @property
    def language_count(self) -> int:
        return len({c.language for c in self.candidates})


# ── Safety checks ──────────────────────────────────────────────────────────

def _is_sip_protected(path: Path) -> bool:
    return any(str(path).startswith(p) for p in SIP_PROTECTED_PREFIXES)


def _is_app_store_app(app_path: Path) -> bool:
    """App Store apps have a receipt — send2trash inside them breaks updates."""
    return (app_path / "Contents" / "_MASReceipt" / "receipt").exists()


def _has_mac_lock(app_path: Path) -> bool:
    """
    Check for com.apple.macl (Mandatory Access Control Label).
    Set by commercial installers — cannot be removed or bypassed even by root.
    """
    try:
        result = subprocess.run(
            ["xattr", str(app_path)],
            capture_output=True, text=True, timeout=5,
        )
        return "com.apple.macl" in result.stdout
    except Exception:
        return False


# ── Size helper ────────────────────────────────────────────────────────────

def _du_size(path: Path) -> int:
    """Fast APFS-aware size using du -sk."""
    try:
        result = subprocess.run(
            ["du", "-sk", str(path)],
            capture_output=True, text=True, timeout=15,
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


# ── Scanner ────────────────────────────────────────────────────────────────

def _find_lproj_in_dir(
    directory: Path,
    app_name: str,
    app_path: Path,
    keep: Set[str],
    is_framework: bool = False,
) -> List[LprojCandidate]:
    """Find removable .lproj folders in a given Resources directory."""
    candidates: List[LprojCandidate] = []
    if not directory.is_dir():
        return candidates

    for item in directory.iterdir():
        if item.suffix != ".lproj" or not item.is_dir():
            continue
        lang = item.stem
        # Always keep Base and anything in the keep list
        if lang in ALWAYS_KEEP or lang in keep:
            continue
        size = _du_size(item)
        candidates.append(LprojCandidate(
            app_name=app_name,
            app_path=app_path,
            lproj_path=item,
            language=lang,
            size_bytes=size,
            is_framework=is_framework,
        ))

    return candidates


def scan_language_files(
    search_roots: Optional[List[str]] = None,
    keep_languages: Optional[Set[str]] = None,
    include_frameworks: bool = False,
    verbose: bool = False,
    quiet: bool = False,
    excludes: Optional[Iterable[str]] = None,
) -> LanguageScanResult:
    """
    Scan /Applications for unused .lproj translation folders.

    Parameters
    ----------
    search_roots      : Override default search paths.
    keep_languages    : Set of language codes to keep. Defaults to English variants.
    include_frameworks: Also scan .lproj inside bundled frameworks.
    verbose           : Print per-app progress.
    """
    from localclean.core.scanner import _matches_exclude

    roots = search_roots or SEARCH_ROOTS
    keep = keep_languages if keep_languages is not None else DEFAULT_KEEP_LANGUAGES
    result = LanguageScanResult()

    all_apps: List[Path] = []
    for root in roots:
        root_path = Path(root)
        if not root_path.exists():
            continue
        for item in root_path.iterdir():
            if item.suffix == ".app" and item.is_dir():
                all_apps.append(item)

    if not all_apps:
        return result

    for app_path in track(all_apps, description="Scanning languages...", console=console, disable=quiet):
        app_name = app_path.stem

        if excludes and _matches_exclude(app_path, excludes):
            continue

        if _is_sip_protected(app_path):
            result.skipped_protected += 1
            continue

        if _is_app_store_app(app_path):
            result.skipped_app_store += 1
            if verbose:
                rprint(f"[dim]  Skip (App Store): {app_name}[/dim]")
            continue

        if _has_mac_lock(app_path):
            result.skipped_mac_locked += 1
            if verbose:
                rprint(f"[dim]  Skip (MAC-locked): {app_name}[/dim]")
            continue

        # Main Resources folder
        resources_dir = app_path / "Contents" / "Resources"
        found = _find_lproj_in_dir(resources_dir, app_name, app_path, keep, is_framework=False)
        if excludes:
            found = [c for c in found if not _matches_exclude(c.lproj_path, excludes)]
        result.candidates.extend(found)

        if verbose and found:
            total = sum(c.size_bytes for c in found)
            rprint(f"[yellow]  {app_name}[/] — {len(found)} languages, {_human_size(total)}")

        # Optionally also scan bundled frameworks
        if include_frameworks:
            fw_dir = app_path / "Contents" / "Frameworks"
            if fw_dir.is_dir():
                for fw in fw_dir.rglob("Resources"):
                    if fw.is_dir():
                        fw_found = _find_lproj_in_dir(
                            fw, app_name, app_path, keep, is_framework=True
                        )
                        if excludes:
                            fw_found = [
                                c for c in fw_found
                                if not _matches_exclude(c.lproj_path, excludes)
                            ]
                        result.candidates.extend(fw_found)

    return result


# ── Display ────────────────────────────────────────────────────────────────

def display_scan_results(scan: LanguageScanResult, top_n: int = 30) -> None:
    """Show scan results grouped by app, sorted by total saving."""
    if not scan.candidates:
        rprint("[green]No unused language files found.[/]")
        rprint("[dim]Your apps may already be lean, or only App Store apps were found.[/]")
        return

    # Group by app, sum sizes
    from collections import defaultdict
    by_app: dict = defaultdict(list)
    for c in scan.candidates:
        by_app[c.app_name].append(c)

    # Sort apps by total size descending
    app_totals = sorted(
        [(name, items) for name, items in by_app.items()],
        key=lambda x: sum(c.size_bytes for c in x[1]),
        reverse=True,
    )

    table = Table(
        title=f"Unused Language Files — {scan.app_count} apps  |  "
              f"{scan.language_count} languages  |  ~{_human_size(scan.total_size)} saving",
        show_lines=False,
        expand=True,
    )
    table.add_column("App", style="cyan", no_wrap=True)
    table.add_column("Languages to remove", style="dim", overflow="fold")
    table.add_column("Count", justify="right")
    table.add_column("Est. Saving", justify="right", style="green")

    shown = 0
    for app_name, items in app_totals:
        if shown >= top_n:
            break
        total = sum(c.size_bytes for c in items)
        langs = sorted({c.language for c in items})
        # Show first 8 languages then "..."
        lang_str = ", ".join(langs[:8])
        if len(langs) > 8:
            lang_str += f" +{len(langs) - 8} more"
        table.add_row(
            app_name,
            lang_str,
            str(len(items)),
            _human_size(total),
        )
        shown += 1

    if len(app_totals) > top_n:
        table.add_row(
            f"... +{len(app_totals) - top_n} more apps", "", "", ""
        )

    console.print(table)

    if scan.skipped_app_store:
        rprint(f"[dim]  Skipped {scan.skipped_app_store} App Store app(s).[/]")
    if scan.skipped_mac_locked:
        rprint(f"[dim]  Skipped {scan.skipped_mac_locked} MAC-locked app(s) (Microsoft, OneDrive etc.) — installer tamper-lock.[/]")
    if scan.skipped_protected:
        rprint(f"[dim]  Skipped {scan.skipped_protected} SIP-protected location(s).[/]")

    rprint(f"\n[bold]Estimated total saving:[/] [green]{_human_size(scan.total_size)}[/]")
    rprint(f"[dim]Keeping: {', '.join(sorted(DEFAULT_KEEP_LANGUAGES))}[/]")


# ── Executor ───────────────────────────────────────────────────────────────

def execute_language_removal(
    candidates: List[LprojCandidate],
    dry_run: bool = True,
) -> List[RemovalResult]:
    """
    Remove unused .lproj folders using send2trash (recoverable).

    Parameters
    ----------
    candidates : From scan_language_files().
    dry_run    : If True (default), shows plan without making changes.
    """
    if dry_run:
        rprint("\n[bold yellow]DRY RUN — No changes will be made.[/]")
        rprint(f"Would remove {len(candidates)} language folders across "
               f"{len({c.app_name for c in candidates})} apps.")
        return [
            RemovalResult(
                candidate=c, success=True,
                bytes_freed=c.size_bytes,
                skipped=True, skip_reason="dry_run",
            )
            for c in candidates
        ]

    try:
        from send2trash import send2trash
    except ImportError:
        rprint("[red]send2trash not installed. Run: pip install send2trash[/]")
        return []

    rprint(f"\n[bold red]EXECUTING — Removing {len(candidates)} language folders...[/]")

    results: List[RemovalResult] = []
    total_freed = 0

    for c in track(candidates, description="Removing...", console=console):
        if not c.lproj_path.exists():
            results.append(RemovalResult(
                candidate=c, success=False, error="Path no longer exists"
            ))
            continue
        try:
            size_before = _du_size(c.lproj_path)
            send2trash(str(c.lproj_path))
            total_freed += size_before
            results.append(RemovalResult(
                candidate=c, success=True, bytes_freed=size_before
            ))
        except Exception as e:
            err = str(e)
            results.append(RemovalResult(
                candidate=c, success=False, error=err
            ))
            if "Operation not permitted" in err or "Permission" in err:
                rprint(f"  [yellow]⚠[/] {c.app_name}/{c.language}.lproj — permission denied (MAC-locked app)")
            else:
                rprint(f"  [red]✗[/] {c.app_name}/{c.language}.lproj — {err}")

    succeeded = sum(1 for r in results if r.success)
    failed = sum(1 for r in results if not r.success)

    rprint(f"\n[bold]Removed:[/] [green]{succeeded}[/] folders  "
           f"[dim]Failed: {failed}[/]")
    rprint(f"[bold]Total freed:[/] [green]{_human_size(total_freed)}[/]")
    rprint("[dim]All removed items are in your Trash — recoverable for ~30 days.[/]")

    return results


# ── Report ─────────────────────────────────────────────────────────────────

def generate_language_report(results: List[RemovalResult], dry_run: bool) -> Path:
    """Save Markdown + JSON report to ~/localclean/reports/."""
    import json
    from datetime import datetime

    report_dir = Path.home() / "localclean" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    md_path = report_dir / f"{timestamp}_language_files.md"
    json_path = report_dir / f"{timestamp}_language_files.json"

    total_freed = sum(r.bytes_freed for r in results if r.success and not r.skipped)
    total_estimated = sum(r.candidate.size_bytes for r in results)
    app_count = len({r.candidate.app_name for r in results})
    lang_count = len({r.candidate.language for r in results})

    md_lines = [
        f"# localclean Language Files Report — {timestamp}",
        "",
        f"**Mode:** {'Dry Run' if dry_run else 'Executed'}",
        f"**Folders processed:** {len(results)}",
        f"**Apps affected:** {app_count}",
        f"**Languages removed:** {lang_count}",
        "",
        "## Summary",
        "",
        f"- **Estimated saving:** {_human_size(total_estimated)}",
        f"- **Actual freed:** {_human_size(total_freed) if not dry_run else 'N/A (dry run)'}",
        "",
        "## Results by App",
        "",
    ]

    from collections import defaultdict
    by_app: dict = defaultdict(list)
    for r in results:
        by_app[r.candidate.app_name].append(r)

    for app_name, app_results in sorted(by_app.items()):
        app_freed = sum(r.bytes_freed for r in app_results if r.success)
        md_lines.append(f"### {app_name} — {_human_size(app_freed)}")
        md_lines.append("")
        md_lines.append("| Language | Size | Status |")
        md_lines.append("|----------|------|--------|")
        for r in sorted(app_results, key=lambda x: x.candidate.language):
            status = "dry-run" if r.skipped else ("✓" if r.success else f"✗ {r.error}")
            md_lines.append(
                f"| {r.candidate.language} | {_human_size(r.candidate.size_bytes)} | {status} |"
            )
        md_lines.append("")

    md_lines.extend([
        "---",
        "",
        "*Removed using `send2trash` — all items recoverable from Trash.*",
        f"*Report generated by localclean at {datetime.now().isoformat()}*",
    ])

    md_path.write_text("\n".join(md_lines))

    json_data = {
        "timestamp": timestamp,
        "task": "language_files",
        "dry_run": dry_run,
        "summary": {
            "folders_processed": len(results),
            "apps_affected": app_count,
            "languages_removed": lang_count,
            "total_estimated": total_estimated,
            "total_freed": total_freed,
        },
        "results": [
            {
                "app": r.candidate.app_name,
                "language": r.candidate.language,
                "path": str(r.candidate.lproj_path),
                "size_bytes": r.candidate.size_bytes,
                "success": r.success,
                "bytes_freed": r.bytes_freed,
                "error": r.error,
            }
            for r in results
        ],
    }
    json_path.write_text(json.dumps(json_data, indent=2))
    (report_dir / "latest.txt").write_text(str(md_path))

    return md_path
