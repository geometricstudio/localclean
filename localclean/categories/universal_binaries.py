"""
Universal Binaries cleanup for Apple Silicon Macs.

On an M2 Mac Mini, every "fat" app binary ships with both:
  - arm64  (what your chip actually runs)
  - x86_64 (Intel code — dead weight you'll never execute)

This module finds those fat binaries, estimates savings, and can strip the Intel
slice using macOS's built-in `lipo` tool — leaving a native ARM64-only binary.

Safety model
------------
- Dry-run by default (same as all localclean modules)
- App Store apps are ALWAYS skipped (receipt file present — modifying breaks them)
- SIP-protected system paths are ALWAYS skipped
- After thinning, each binary is re-signed with an ad-hoc signature
  (`codesign --force --sign -`). This REPLACES the developer's signature, so
  the app's seal and Team ID are lost; if the re-sign fails the original is restored
- Opt-in only: the CLI requires --execute AND --modify-apps
- Results logged in the standard localclean report format
- NOT a send2trash operation — lipo modifies files in-place
  Time Machine is the only undo once a thinning has succeeded

What we target
--------------
- /Applications (main)
- ~/Applications (user installs)
- Main executable inside each .app bundle (Contents/MacOS/<name>)
- Frameworks bundled inside the app (Contents/Frameworks/*.framework/*)

What we deliberately skip
--------------------------
- App Store apps (_MASReceipt present) — modifying breaks App Store validation
- /System, /usr, /bin, /sbin, /Library/Apple — SIP protected
- Anything outside known .app bundle structures
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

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

SIP_PROTECTED_PREFIXES: Tuple[str, ...] = (
    "/System",
    "/usr",
    "/bin",
    "/sbin",
    "/Library/Apple",
)

# arm64e is Apple Silicon enhanced — treat same as arm64 for thinning purposes
VALID_ARM_ARCHS = {"arm64", "arm64e"}


# ── Data models ────────────────────────────────────────────────────────────

@dataclass
class ThinningCandidate:
    """A single fat binary that can have its Intel slice removed."""
    app_name: str
    app_path: Path
    binary_path: Path
    architectures: List[str]
    size_bytes: int
    estimated_saving_bytes: int
    is_main_executable: bool = True


@dataclass
class ThinningResult:
    """Outcome for a single binary thinning operation."""
    candidate: ThinningCandidate
    success: bool
    bytes_saved: int = 0
    error: str = ""
    skipped: bool = False
    skip_reason: str = ""


@dataclass
class UniversalBinaryScanResult:
    """Aggregated scan result across all apps."""
    candidates: List[ThinningCandidate] = field(default_factory=list)
    skipped_app_store: int = 0
    skipped_protected: int = 0
    skipped_mac_locked: int = 0  # com.apple.macl — installer tamper-lock, immovable even by root
    errors: List[str] = field(default_factory=list)

    @property
    def total_estimated_saving(self) -> int:
        return sum(c.estimated_saving_bytes for c in self.candidates)

    @property
    def app_count(self) -> int:
        return len({c.app_name for c in self.candidates})


# ── Safety checks ──────────────────────────────────────────────────────────

def _is_sip_protected(path: Path) -> bool:
    path_str = str(path)
    return any(path_str.startswith(prefix) for prefix in SIP_PROTECTED_PREFIXES)


def _is_app_store_app(app_path: Path) -> bool:
    """
    App Store apps have a receipt file. Modifying them breaks App Store
    validation and may prevent future updates. Always skip these.
    """
    receipt = app_path / "Contents" / "_MASReceipt" / "receipt"
    return receipt.exists()


def _has_mac_lock(app_path: Path) -> bool:
    """
    Check for com.apple.macl (Mandatory Access Control Label).
    Set by commercial installers (Microsoft Office, etc.) as tamper protection.
    Cannot be removed even by root without disabling SIP. Always skip these.
    """
    try:
        result = subprocess.run(
            ["xattr", str(app_path)],
            capture_output=True, text=True, timeout=5,
        )
        return "com.apple.macl" in result.stdout
    except Exception:
        return False


def _get_architectures(binary_path: Path) -> Optional[List[str]]:
    """
    Run `lipo -info` on a binary. Returns list of architectures for fat
    binaries, or None for thin binaries / unreadable files.
    Handles both arm64 and arm64e (Apple Silicon enhanced).
    """
    try:
        result = subprocess.run(
            ["lipo", "-info", str(binary_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        stdout = result.stdout.strip()
        # Fat binary output: "Architectures in the fat file: /path are: x86_64 arm64"
        if "Architectures in the fat file" in stdout and "are:" in stdout:
            archs_part = stdout.split("are:")[-1].strip()
            return archs_part.split()
        return None
    except Exception:
        return None


def _get_arm_arch(architectures: List[str]) -> str:
    """Return the ARM architecture present (arm64e takes priority over arm64)."""
    if "arm64e" in architectures:
        return "arm64e"
    return "arm64"


def _estimate_saving(binary_path: Path, architectures: List[str]) -> int:
    """
    Estimate bytes saved by removing x86_64 slice.
    Intel slice is typically ~45% of the fat binary size (conservative estimate).
    """
    try:
        size = binary_path.stat().st_size
        if len(architectures) == 2:
            return int(size * 0.45)
        intel_count = sum(1 for a in architectures if a in ("x86_64", "i386"))
        return int(size * (intel_count / len(architectures)) * 0.90)
    except Exception:
        return 0


def _find_main_executable(app_path: Path) -> Optional[Path]:
    """Locate the main executable at Contents/MacOS/<name>."""
    macos_dir = app_path / "Contents" / "MacOS"
    if not macos_dir.is_dir():
        return None
    executables = [f for f in macos_dir.iterdir() if f.is_file()]
    if not executables:
        return None
    # Prefer the one matching the .app name
    for exe in executables:
        if exe.name == app_path.stem:
            return exe
    return executables[0]


def _find_bundled_frameworks(app_path: Path) -> List[Path]:
    """Find executables inside bundled frameworks (Contents/Frameworks/)."""
    frameworks_dir = app_path / "Contents" / "Frameworks"
    if not frameworks_dir.is_dir():
        return []
    binaries: List[Path] = []
    for fw in frameworks_dir.rglob("*.framework"):
        fw_name = fw.stem
        # Versioned layout: Versions/A/<name>
        versioned = fw / "Versions" / "A" / fw_name
        if versioned.is_file():
            binaries.append(versioned)
        else:
            # Flat layout: <name>/<name>
            flat = fw / fw_name
            if flat.is_file():
                binaries.append(flat)
    return binaries


# ── Scanner ────────────────────────────────────────────────────────────────

def scan_universal_binaries(
    search_roots: Optional[List[str]] = None,
    include_frameworks: bool = False,
    verbose: bool = False,
    excludes: Optional[List[str]] = None,
) -> UniversalBinaryScanResult:
    """
    Scan /Applications and ~/Applications for fat binaries with Intel slices.

    Parameters
    ----------
    search_roots       : Override default search paths.
    include_frameworks : Also scan bundled frameworks (slower, more complete).
    verbose            : Print per-app progress.
    """
    from localclean.core.scanner import _matches_exclude

    roots = search_roots or SEARCH_ROOTS
    result = UniversalBinaryScanResult()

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

    for app_path in track(all_apps, description="Scanning app bundles...", console=console):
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

        # Check main executable
        main_exe = _find_main_executable(app_path)
        if main_exe:
            archs = _get_architectures(main_exe)
            if archs and "x86_64" in archs and any(a in VALID_ARM_ARCHS for a in archs):
                try:
                    size = main_exe.stat().st_size
                    result.candidates.append(ThinningCandidate(
                        app_name=app_name,
                        app_path=app_path,
                        binary_path=main_exe,
                        architectures=archs,
                        size_bytes=size,
                        estimated_saving_bytes=_estimate_saving(main_exe, archs),
                        is_main_executable=True,
                    ))
                    if verbose:
                        rprint(f"[yellow]  Found:[/] {app_name} ({', '.join(archs)})")
                except Exception as e:
                    result.errors.append(f"{app_name}: {e}")

        # Optionally scan bundled frameworks too
        if include_frameworks:
            for fw_binary in _find_bundled_frameworks(app_path):
                archs = _get_architectures(fw_binary)
                if archs and "x86_64" in archs and any(a in VALID_ARM_ARCHS for a in archs):
                    try:
                        size = fw_binary.stat().st_size
                        result.candidates.append(ThinningCandidate(
                            app_name=app_name,
                            app_path=app_path,
                            binary_path=fw_binary,
                            architectures=archs,
                            size_bytes=size,
                            estimated_saving_bytes=_estimate_saving(fw_binary, archs),
                            is_main_executable=False,
                        ))
                    except Exception:
                        pass

    return result


# ── Display ────────────────────────────────────────────────────────────────

def _human_size(num_bytes: int) -> str:
    for unit in ["B", "KB", "MB", "GB"]:
        if num_bytes < 1024.0:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


def display_scan_results(scan: UniversalBinaryScanResult) -> None:
    """Pretty-print scan results using Rich."""
    if not scan.candidates:
        rprint("[green]No universal binaries found in scanned locations.[/]")
        rprint("[dim]Your apps may already be ARM64-native, or only App Store apps were found.[/]")
        return

    table = Table(
        title=f"Universal Binaries — {scan.app_count} apps  |  ~{_human_size(scan.total_estimated_saving)} estimated saving",
        show_lines=False,
        expand=True,
    )
    table.add_column("App", style="cyan", no_wrap=True)
    table.add_column("Binary", style="dim", overflow="fold")
    table.add_column("Architectures", justify="center")
    table.add_column("Current Size", justify="right", style="yellow")
    table.add_column("Est. Saving", justify="right", style="green")

    for c in sorted(scan.candidates, key=lambda x: x.estimated_saving_bytes, reverse=True):
        arch_str = " + ".join(c.architectures)
        binary_label = "main" if c.is_main_executable else c.binary_path.name
        table.add_row(
            c.app_name,
            binary_label,
            arch_str,
            _human_size(c.size_bytes),
            _human_size(c.estimated_saving_bytes),
        )

    console.print(table)

    if scan.skipped_app_store:
        rprint(f"[dim]  Skipped {scan.skipped_app_store} App Store app(s) — modifying breaks App Store validation.[/]")
    if scan.skipped_mac_locked:
        rprint(f"[dim]  Skipped {scan.skipped_mac_locked} MAC-locked app(s) (Microsoft, Ghostty etc.) — installer tamper-lock, immovable even by root.[/]")
    if scan.skipped_protected:
        rprint(f"[dim]  Skipped {scan.skipped_protected} SIP-protected location(s).[/]")

    rprint(f"\n[bold]Estimated total saving:[/] [green]{_human_size(scan.total_estimated_saving)}[/]")
    rprint("[dim]Actual results depend on Intel/ARM slice ratio per binary.[/]")


# ── Executor ───────────────────────────────────────────────────────────────

def _safe_unlink(path: Path, use_sudo: bool = False) -> None:
    """Delete a file even if it's root-owned (happens when sudo lipo created it)."""
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        if use_sudo:
            subprocess.run(["sudo", "rm", "-f", str(path)], capture_output=True)
def _install_file(src: Path, dst: Path, use_sudo: bool) -> str:
    """Move src over dst. Returns an error message, or "" on success."""
    if use_sudo:
        stage_path = Path("/tmp") / (dst.name + ".lc_stage")
        _safe_unlink(stage_path, use_sudo=True)
        cp_result = subprocess.run(
            ["sudo", "cp", str(src), str(stage_path)],
            capture_output=True, timeout=30,
        )
        if cp_result.returncode != 0:
            return "sudo cp failed"
        mv_result = subprocess.run(
            ["sudo", "mv", str(stage_path), str(dst)],
            capture_output=True, timeout=30,
        )
        if mv_result.returncode != 0:
            _safe_unlink(stage_path, use_sudo)
            return "sudo mv failed"
        return ""
    os.replace(str(src), str(dst))
    return ""


def _thin_binary(binary_path: Path, use_sudo: bool = False) -> Tuple[bool, int, str]:
    """
    Strip x86_64 slice using lipo, then re-sign with ad-hoc signature.

    Uses `-remove x86_64` (not `-thin arm64`) so it works correctly regardless
    of whether the ARM slice is arm64 or arm64e. More robust on real-world apps.

    Returns (success, bytes_saved, error_message).
    """
    if not binary_path.exists():
        return False, 0, "Binary not found"

    original_size = binary_path.stat().st_size
    sudo_prefix = ["sudo"] if use_sudo else []
    tmp_path = Path("/tmp") / (binary_path.name + ".lc_arm64_tmp")

    # Clean up any stale tmp from a previous sudo run (may be root-owned)
    _safe_unlink(tmp_path, use_sudo=True)  # always try sudo rm for stale root files

    try:
        # Step 1: Remove the x86_64 slice, keep whatever ARM slice is present
        result = subprocess.run(
            sudo_prefix + ["lipo", str(binary_path), "-remove", "x86_64", "-output", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode != 0:
            _safe_unlink(tmp_path, use_sudo)
            err = result.stderr.strip()
            if "Operation not permitted" in err or "Permission denied" in err:
                return False, 0, "Permission denied — try running localclean with sudo"
            if "does not contain" in err or "can't thin" in err:
                return False, 0, "No x86_64 slice found — binary may already be ARM-only"
            return False, 0, f"lipo failed: {err}"

        if not tmp_path.exists() or tmp_path.stat().st_size == 0:
            _safe_unlink(tmp_path, use_sudo)
            return False, 0, "lipo produced no output"

        # Step 2: Verify x86_64 is gone from the thinned binary
        verify = subprocess.run(
            ["lipo", "-info", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if "x86_64" in verify.stdout:
            _safe_unlink(tmp_path, use_sudo)
            return False, 0, "x86_64 slice still present after thinning — original untouched"

        thinned_size = tmp_path.stat().st_size
        if thinned_size >= original_size:
            _safe_unlink(tmp_path, use_sudo)
            return False, 0, "Thinned binary is not smaller — skipping"

        # Step 3: Preserve original permissions
        orig_mode = binary_path.stat().st_mode
        tmp_path.chmod(orig_mode)

        # Step 4: Keep a copy of the original so a failed re-sign can be undone
        backup_path = Path("/tmp") / (binary_path.name + ".lc_orig_backup")
        _safe_unlink(backup_path, use_sudo=True)
        shutil.copy2(str(binary_path), str(backup_path))

        # Step 5: Replace original with thinned binary
        err = _install_file(tmp_path, binary_path, use_sudo)
        if err:
            _safe_unlink(tmp_path, use_sudo)
            _safe_unlink(backup_path, use_sudo)
            return False, 0, err

        _safe_unlink(tmp_path, use_sudo)

        # Step 6: Re-sign with ad-hoc signature; undo the thinning if that fails
        codesign_cmd = sudo_prefix + [
            "codesign", "--force", "--sign", "-",
            "--preserve-metadata=entitlements", str(binary_path)
        ]
        try:
            sign = subprocess.run(
                codesign_cmd, capture_output=True, text=True, timeout=30,
            )
            sign_err = "" if sign.returncode == 0 else (
                sign.stderr.strip() or f"exit {sign.returncode}"
            )
        except subprocess.TimeoutExpired:
            sign_err = "timed out"
        if sign_err:
            restore_err = _install_file(backup_path, binary_path, use_sudo)
            if restore_err:
                return False, 0, (
                    f"codesign failed ({sign_err}) and restore failed ({restore_err}); "
                    f"original saved at {backup_path}"
                )
            _safe_unlink(backup_path, use_sudo)
            return False, 0, f"codesign failed ({sign_err}) — original restored"

        _safe_unlink(backup_path, use_sudo)
        new_size = binary_path.stat().st_size
        return True, max(0, original_size - new_size), ""

    except subprocess.TimeoutExpired:
        _safe_unlink(tmp_path, use_sudo)
        return False, 0, "Timed out"
    except PermissionError:
        _safe_unlink(tmp_path, use_sudo)
        return False, 0, "Permission denied — try running localclean with sudo"
    except Exception as e:
        _safe_unlink(tmp_path, use_sudo)
        return False, 0, str(e)


def execute_thinning(
    candidates: List[ThinningCandidate],
    dry_run: bool = True,
    use_sudo: bool = False,
) -> List[ThinningResult]:
    """
    Execute or simulate stripping Intel slices from all candidates.

    Parameters
    ----------
    candidates : From scan_universal_binaries().
    dry_run    : If True (default), shows plan without making changes.
    use_sudo   : Use sudo for lipo + file replacement (needed for /Applications).
    """
    if not dry_run and platform.machine() != "arm64":
        # Defence in depth: the CLI checks too, but this is where apps get modified.
        raise RuntimeError(
            "Refusing to strip Intel slices: this Mac is not Apple Silicon."
        )
    if dry_run:
        rprint("\n[bold yellow]DRY RUN — No changes will be made.[/]")
        rprint(f"Would process {len(candidates)} binaries across "
               f"{len({c.app_name for c in candidates})} apps.")
        for c in candidates:
            arm_arch = _get_arm_arch(c.architectures)
            rprint(f"  [cyan]{c.app_name}[/]  →  strip x86_64, keep {arm_arch}, re-sign  "
                   f"~{_human_size(c.estimated_saving_bytes)} saving")
        return [
            ThinningResult(
                candidate=c, success=True,
                bytes_saved=c.estimated_saving_bytes,
                skipped=True, skip_reason="dry_run"
            )
            for c in candidates
        ]

    sudo_note = " (sudo mode)" if use_sudo else ""
    rprint(f"\n[bold red]EXECUTING{sudo_note} — Stripping Intel slices from {len(candidates)} binaries...[/]")

    if use_sudo:
        # Refresh sudo credentials using the real TTY before entering the loop.
        # subprocess.run with capture_output=True suppresses the TTY, so sudo
        # can't prompt for a password inside the loop. This one call uses the
        # real terminal, caches credentials for ~5 minutes, and all subsequent
        # sudo calls in the loop succeed silently.
        rprint("[dim]Refreshing sudo credentials (you may be prompted for your password)...[/]")
        refresh = subprocess.run(["sudo", "-v"], timeout=60)
        if refresh.returncode != 0:
            rprint("[red]sudo credentials could not be established. Aborting.[/]")
            return []
        rprint("[green]✓ sudo ready[/]\n")

    results: List[ThinningResult] = []
    total_saved = 0

    for c in track(candidates, description="Thinning...", console=console):
        try:
            success, bytes_saved, error = _thin_binary(c.binary_path, use_sudo=use_sudo)
        except Exception as e:
            success, bytes_saved, error = False, 0, f"Unexpected error: {e}"
        results.append(ThinningResult(
            candidate=c, success=success,
            bytes_saved=bytes_saved, error=error,
        ))
        if success:
            total_saved += bytes_saved
            rprint(f"  [green]✓[/] {c.app_name}  saved {_human_size(bytes_saved)}")
        else:
            rprint(f"  [red]✗[/] {c.app_name}  — {error}")

    rprint(f"\n[bold]Total actually reclaimed:[/] [green]{_human_size(total_saved)}[/]")
    return results


# ── Report ─────────────────────────────────────────────────────────────────

def generate_thinning_report(results: List[ThinningResult], dry_run: bool) -> Path:
    """Save Markdown + JSON report to ~/localclean/reports/ (standard format)."""
    import json
    from datetime import datetime

    report_dir = Path.home() / "localclean" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    md_path = report_dir / f"{timestamp}_universal_binaries.md"
    json_path = report_dir / f"{timestamp}_universal_binaries.json"

    total_saved = sum(r.bytes_saved for r in results if r.success and not r.skipped)
    total_estimated = sum(r.candidate.estimated_saving_bytes for r in results)
    app_count = len({r.candidate.app_name for r in results})

    md_lines = [
        f"# localclean Universal Binaries Report — {timestamp}",
        "",
        f"**Mode:** {'Dry Run (no changes made)' if dry_run else 'Executed'}",
        f"**Binaries processed:** {len(results)}",
        f"**Apps affected:** {app_count}",
        "",
        "## Summary",
        "",
        f"- **Estimated saving:** {_human_size(total_estimated)}",
        f"- **Actual reclaimed:** {_human_size(total_saved) if not dry_run else 'N/A (dry run)'}",
        "",
        "## Results",
        "",
        "| App | Binary | Status | Saved |",
        "|-----|--------|--------|-------|",
    ]

    for r in results:
        if r.skipped:
            status = f"dry-run ({_human_size(r.candidate.estimated_saving_bytes)} estimated)"
        elif r.success:
            status = "✓ Thinned"
        else:
            status = f"✗ {r.error}"
        saved = _human_size(r.bytes_saved) if r.bytes_saved > 0 else "—"
        md_lines.append(
            f"| {r.candidate.app_name} | {r.candidate.binary_path.name} | {status} | {saved} |"
        )

    md_lines.extend([
        "",
        "---",
        "",
        "*Intel (x86_64) slices removed using macOS `lipo`.*",
        "*Each binary re-signed with ad-hoc signature (`codesign --force --sign -`).*",
        "*App Store apps and SIP-protected paths were not modified.*",
        "",
        f"*Report generated by localclean at {datetime.now().isoformat()}*",
    ])

    md_path.write_text("\n".join(md_lines))

    json_data = {
        "timestamp": timestamp,
        "task": "universal_binaries",
        "dry_run": dry_run,
        "summary": {
            "binaries_processed": len(results),
            "apps_affected": app_count,
            "total_estimated_saving": total_estimated,
            "total_actual_saved": total_saved,
        },
        "results": [
            {
                "app": r.candidate.app_name,
                "binary": str(r.candidate.binary_path),
                "architectures": r.candidate.architectures,
                "success": r.success,
                "bytes_saved": r.bytes_saved,
                "error": r.error,
            }
            for r in results
        ],
    }
    json_path.write_text(json.dumps(json_data, indent=2))

    # Update the standard latest.txt pointer
    (report_dir / "latest.txt").write_text(str(md_path))

    return md_path
