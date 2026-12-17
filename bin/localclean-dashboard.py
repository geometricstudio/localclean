#!/usr/bin/env python3
"""
localclean Dashboard - PyWebView native window GUI.

Loads dashboard.html from the same directory, keeping HTML/JS
separate from Python to avoid string escaping issues.

Usage:
    python3 bin/localclean-dashboard.py
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
HTML_FILE   = Path(__file__).resolve().parent / "dashboard.html"
LOG_FILE    = Path.home() / "localclean" / "dashboard.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(PROJECT_DIR))


def _inside(path, *roots) -> bool:
    """True when `path`, with symlinks and .. resolved, sits strictly inside a root.

    A plain startswith() let "/Applications/../etc" or "~/Documents" itself
    through, and "/Users/graeme2" passed a check for "/Users/graeme".
    """
    try:
        p = Path(str(path)).expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    for root in roots:
        r = Path(root).expanduser().resolve()
        if p != r and p.is_relative_to(r):
            return True
    return False


def _log(msg: str) -> None:
    """Append a timestamped line to the dashboard log."""
    from datetime import datetime
    try:
        with open(LOG_FILE, "a") as f:
            f.write(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}\n")
    except Exception:
        pass


class DashboardApi:
    """Methods callable from JavaScript via pywebview.api.*"""

    def smartscan(self) -> str:
        """Run smartscan --json via CLI subprocess and return raw JSON string."""
        try:
            from localclean.launch import cli_command
            venv_python = PROJECT_DIR / ".venv" / "bin" / "python"

            result = subprocess.run(
                cli_command(venv_python) + ["smartscan", "--json"],
                capture_output=True,
                text=True,
                timeout=180,
                cwd=str(PROJECT_DIR),
            )

            output = result.stdout.strip()

            if not output:
                return json.dumps({
                    "error": result.stderr.strip() or "No output from smartscan",
                    "findings": [], "health": {}, "lm_models": [],
                    "agents": [], "apps": [], "large_files": []
                })

            # Strip any stray lines before the JSON object
            start = output.find('{')
            if start > 0:
                output = output[start:]

            return output

        except subprocess.TimeoutExpired:
            return json.dumps({
                "error": "Scan timed out after 180s",
                "findings": [], "health": {}, "lm_models": [],
                "agents": [], "apps": [], "large_files": []
            })
        except Exception as e:
            return json.dumps({
                "error": str(e),
                "findings": [], "health": {}, "lm_models": [],
                "agents": [], "apps": [], "large_files": []
            })

    # Only what SmartScan findings and the dashboard's own buttons send.
    # Anything else (undo, uninstall, ...) has its own dedicated, checked method.
    ALLOWED_SUBCOMMANDS = frozenset({
        "scan", "large", "memory", "clean", "maintain", "agents", "languages",
        "devclean", "snapshots", "privacy", "protect", "space",
    })
    FORCE_SUBCOMMANDS = frozenset({
        "clean", "maintain", "devclean", "languages", "agents", "privacy", "protect",
    })

    def execute(self, command: str) -> str:
        """Execute a localclean CLI command. Returns JSON with success/error."""
        _log(f"execute() called: {command}")
        try:
            parts = str(command).split()
            if len(parts) < 2 or parts[0] != "localclean" or parts[1] not in self.ALLOWED_SUBCOMMANDS:
                return json.dumps({"success": False, "error": "Command not allowed from the dashboard"})

            from localclean.launch import cli_command
            venv_python = PROJECT_DIR / ".venv" / "bin" / "python"
            args = parts[1:]  # strip 'localclean' prefix

            # Add --force to commands that would otherwise ask on a TTY, so the
            # GUI confirmation replaces the prompt (no TTY in subprocess)
            if args[0] in self.FORCE_SUBCOMMANDS:
                if "--force" not in args and "-f" not in args:
                    args.append("--force")

            # Run subprocess with:
            # - stdin=DEVNULL to prevent TTY prompts even if --force fails
            # - PYTHONUNBUFFERED=1 to flush output immediately
            # - TERM=dumb to suppress Rich formatting (TTY detection)
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["TERM"] = "dumb"  # Disables Rich TTY detection

            result = subprocess.run(
                cli_command(venv_python) + args,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                cwd=str(PROJECT_DIR),
                env=env,
            )

            output = (result.stdout or "") + (result.stderr or "")
            success = result.returncode == 0
            _log(f"  args={args} rc={result.returncode}")
            _log(f"  output tail: {output[-400:] if output else '(empty)'}")

            # Check if command actually executed (non-empty output or success)
            if not output and not success:
                return json.dumps({
                    "success": False,
                    "error": "Command failed with no output",
                    "output": output,
                })

            return json.dumps({
                "success": success,
                "output": output,
                "returncode": result.returncode,
            })

        except subprocess.TimeoutExpired:
            _log("  TIMEOUT after 180s")
            return json.dumps({
                "success": False,
                "error": "Command timed out after 180 seconds"
            })
        except Exception as e:
            import traceback
            _log(f"  EXCEPTION: {type(e).__name__}: {e}")
            return json.dumps({
                "success": False,
                "error": f"{type(e).__name__}: {str(e)}",
                "traceback": traceback.format_exc(),
            })


    def remove_agents(self, labels) -> str:
        """Trash selected user LaunchAgent plists. Never removes localclean."""
        _log(f"remove_agents({labels})")
        try:
            if not isinstance(labels, list) or not labels:
                return json.dumps({"success": False, "error": "No agents selected"})
            from localclean.maintenance.agents import build_launch_agents_trash_plan
            from localclean.core.executor import execute_trash_plan
            safe = [str(x) for x in labels if "localclean" not in str(x).lower()]
            if not safe:
                return json.dumps({"success": False, "error": "Nothing removable (localclean is protected)"})
            plan = build_launch_agents_trash_plan(selected_labels=safe)
            if not plan:
                return json.dumps({"success": False, "error": "No matching LaunchAgent plists"})
            result = execute_trash_plan(
                plan, dry_run=False, task_name="launch_agents", force=True,
            )
            return json.dumps({
                "success": True,
                "moved": result.items_moved,
                "report": str(result.report_path or ""),
                "errors": result.errors,
            })
        except Exception as e:
            _log(f"remove_agents error: {e}")
            return json.dumps({"success": False, "error": str(e)})

    def _uninstall_plan(self, identifier: str, also_remove_app: bool):
        ident = str(identifier or "").strip()
        if not ident:
            raise ValueError("No app specified")
        if ident.startswith("/System/"):
            raise ValueError("System apps cannot be uninstalled")
        from localclean.uninstaller import get_app_info, build_uninstall_plan
        info = get_app_info(ident)
        if not info:
            raise ValueError("App not found")
        if info.path and str(info.path).startswith("/System/"):
            raise ValueError("System apps cannot be uninstalled")
        return info, build_uninstall_plan(info, include_app=bool(also_remove_app))

    def preview_uninstall(self, identifier: str, also_remove_app: bool = False) -> str:
        """Dry-run leftover list for the confirm modal, split by who can remove it."""
        try:
            from localclean.core.executor import human_size
            from localclean.uninstaller import find_vendor_uninstaller, split_admin_items
            info, plan = self._uninstall_plan(identifier, also_remove_app)
            user, admin = split_admin_items(plan)
            vendor = find_vendor_uninstaller(info)
            return json.dumps({
                "success": True,
                "name": info.name,
                "count": len(plan),
                "bytes": sum(i.size_bytes for i in plan),
                "size": human_size(sum(i.size_bytes for i in plan)),
                "items": [str(i.path) for i in user],
                "user_count": len(user),
                "admin_count": len(admin),
                "admin_items": [str(i.path) for i in admin],
                "vendor_uninstaller": str(vendor) if vendor else "",
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    def uninstall_app(self, identifier: str, also_remove_app: bool = False,
                      include_admin: bool = False) -> str:
        """Move leftovers (and optionally the .app) to Trash.

        System-owned items are only touched when include_admin is true; then
        macOS shows its own password dialog. The result says exactly what
        moved and what is still there.
        """
        _log(f"uninstall_app({identifier}, also_remove_app={also_remove_app}, admin={include_admin})")
        try:
            from localclean.core.executor import execute_trash_plan
            from localclean.uninstaller import split_admin_items
            info, plan = self._uninstall_plan(identifier, also_remove_app)
            if not plan:
                return json.dumps({"success": True, "moved": 0, "total": 0,
                                   "message": "No leftovers found", "still_present": []})
            user, admin = split_admin_items(plan)
            errors, report, result = [], "", None
            task = f"uninstall_{info.name.lower().replace(' ', '_')}"
            if user:
                result = execute_trash_plan(
                    user, dry_run=False, task_name=task, force=True,
                )
                errors += result.errors or []
                report = str(result.report_path or "")
            if admin and include_admin:
                from localclean.protect import _admin_trash
                ok, msg = _admin_trash(admin, task_name=task, result=result)
                if not ok:
                    errors.append(msg)
            still = [str(i.path) for i in plan if os.path.lexists(i.path)]
            moved = len(plan) - len(still)
            return json.dumps({
                "success": True,
                "moved": moved,
                "total": len(plan),
                "still_present": still[:30],
                "skipped_admin": len(admin) if not include_admin else 0,
                "report": report,
                "errors": errors,
            })
        except Exception as e:
            _log(f"uninstall_app error: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # ── Opening things in macOS (no Terminal) ──────────────────────────────

    _SETTINGS_URLS = {
        "login_items": "x-apple.systempreferences:com.apple.LoginItems-Settings.extension",
        "software_update": "x-apple.systempreferences:com.apple.Software-Update-Settings.extension",
        "app_store_updates": "macappstore://showUpdatesPage",
    }

    def open_settings(self, which: str) -> str:
        url = self._SETTINGS_URLS.get(str(which))
        if not url:
            return json.dumps({"success": False, "error": "Unknown settings page"})
        r = subprocess.run(["open", url], capture_output=True, text=True, timeout=10)
        return json.dumps({"success": r.returncode == 0, "error": r.stderr.strip()})

    def open_uninstaller(self, path: str) -> str:
        """Open an app's own uninstaller (must be an existing '*ninstall*.app')."""
        p = Path(str(path))
        if not (p.suffix == ".app" and "ninstall" in p.name and p.exists()):
            return json.dumps({"success": False, "error": "Not an uninstaller app"})
        r = subprocess.run(["open", str(p)], capture_output=True, text=True, timeout=10)
        return json.dumps({"success": r.returncode == 0, "error": r.stderr.strip()})

    def reveal(self, path: str) -> str:
        """Show an app or folder in Finder (Applications or home only)."""
        p = Path(str(path))
        if not p.exists() or not _inside(p, "/Applications", Path.home()):
            return json.dumps({"success": False, "error": "Not found"})
        r = subprocess.run(["open", "-R", str(p)], capture_output=True, text=True, timeout=10)
        return json.dumps({"success": r.returncode == 0, "error": r.stderr.strip()})

    def open_update_page(self, path: str) -> str:
        """Open the download page for an app in /Applications, in the browser.

        The page works the URL out from the app's own name, so the dashboard
        can't be used to open arbitrary links.
        """
        p = Path(str(path))
        if not p.exists() or not _inside(p, "/Applications"):
            return json.dumps({"success": False, "error": "Not found"})
        from localclean.maintenance.updates import update_page_url
        name = p.stem if p.suffix == ".app" else p.name
        url = update_page_url(name)
        if not url.startswith("https://"):
            return json.dumps({"success": False, "error": "No download page"})
        r = subprocess.run(["open", url], capture_output=True, text=True, timeout=10)
        return json.dumps({"success": r.returncode == 0, "error": r.stderr.strip()})

    # ── Privacy sweep dry run in Terminal ──────────────────────────────────

    PRIVACY_DRY_RUN = "localclean privacy"

    def privacy_dry_run_in_terminal(self, folder: Path = None, run=None) -> str:
        """Open Terminal running the privacy dry run (read-only).

        Terminal can read folders macOS hides from the dashboard (Recent Items).
        The command goes in a small .command file that Terminal opens, as if
        double-clicked in Finder. Sending it with AppleScript `do script` made
        the window act for the dashboard, with the dashboard's (smaller) access.
        The command is fixed and never includes --execute.
        """
        run = run or subprocess.run
        folder = folder or (Path.home() / "localclean")
        script = folder / "privacy-dry-run.command"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            script.write_text(
                "#!/bin/zsh\n"
                "# Written by the localclean dashboard: dry run only, nothing is removed.\n"
                f'cd {shlex.quote(str(PROJECT_DIR))} && source .venv/bin/activate && {self.PRIVACY_DRY_RUN}\n'
            )
            script.chmod(0o755)
            r = run(["open", "-a", "Terminal", str(script)], capture_output=True, text=True, timeout=10)
            return json.dumps({"success": r.returncode == 0, "error": (r.stderr or "").strip()})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # ── Network watch (Privacy tab) ────────────────────────────────────────

    def network_report(self) -> str:
        """Same as `privacy --net`: samples if due; opening the tab counts as having looked."""
        try:
            from localclean.core import netwatch
            rep, error = netwatch.look()
            return json.dumps({"success": True, "error": error, **netwatch.report_to_dict(rep)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # ── Security updates ───────────────────────────────────────────────────

    def updates_status(self) -> str:
        """Last saved updates check (no network) + live auto-update switches."""
        try:
            from localclean.maintenance.updates import health_row, load_cache, read_auto_settings
            cache = load_cache()
            live = read_auto_settings()
            status, details, _, _ = health_row(cache, live)
            return json.dumps({"cached": bool(cache), "report": cache or {},
                               "status": status, "summary": details})
        except Exception as e:
            return json.dumps({"cached": False, "error": str(e), "status": "unknown", "summary": ""})

    def updates_check(self, verify_signatures: bool = False) -> str:
        """Run the full check (contacts Apple; ~1 min, longer with signatures)."""
        _log(f"updates_check(signatures={verify_signatures})")
        try:
            from localclean.maintenance.updates import run_updates_check
            run_updates_check(online=True, signatures=bool(verify_signatures))
            return self.updates_status()
        except Exception as e:
            _log(f"updates_check error: {e}")
            return json.dumps({"cached": False, "error": str(e), "status": "unknown", "summary": ""})

    def recheck_signature(self, path: str) -> str:
        """Re-verify one app's signature (after a reinstall) and refresh the cache."""
        p = Path(str(path))
        if not _inside(p, "/Applications", Path.home()) or p.suffix != ".app":
            return json.dumps({"cached": False, "error": "Not an app in Applications"})
        try:
            from localclean.maintenance.updates import recheck_signature
            if recheck_signature(str(p)) is None:
                return json.dumps({"cached": False, "error": "Run a check first"})
            return self.updates_status()
        except Exception as e:
            return json.dumps({"cached": False, "error": str(e)})

    def brew_upgrade(self, name: str, kind: str = "cask") -> str:
        """Upgrade one Homebrew cask/formula from a button."""
        import re as _re
        name = str(name or "")
        if not _re.fullmatch(r"[A-Za-z0-9@._+-]+", name):
            return json.dumps({"success": False, "error": "Invalid name"})
        from localclean.maintenance.updates import _find_tool
        brew = _find_tool("brew")
        if not brew:
            return json.dumps({"success": False, "error": "Homebrew not found"})
        cmd = [brew, "upgrade"] + (["--cask"] if kind == "cask" else []) + [name]
        _log(f"brew_upgrade {cmd}")
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=900,
                               stdin=subprocess.DEVNULL,
                               env={**os.environ, "HOMEBREW_NO_ENV_HINTS": "1"})
        except subprocess.TimeoutExpired:
            return json.dumps({"success": False, "error": "Timed out after 15 minutes"})
        out = (r.stdout + r.stderr).strip()
        err = ""
        if r.returncode != 0:
            err = out.splitlines()[-1] if out else f"brew exit {r.returncode}"
            if "sudo" in out.lower() or "password" in out.lower():
                err = "This update needs your password — run it once in Terminal: brew upgrade --cask " + name
        status = None
        if r.returncode == 0:
            try:
                from localclean.maintenance.updates import forget_outdated
                if forget_outdated(name, "brew-cask" if kind == "cask" else "brew-formula") is not None:
                    status = json.loads(self.updates_status())
            except Exception as e:
                _log(f"forget_outdated failed: {e}")
        return json.dumps({"success": r.returncode == 0, "error": err,
                           "output": out[-1500:], "status": status})

    # ── Background Items (System Settings → Login Items) ───────────────────

    _HELPER_DIRS = ("/Library/LaunchAgents/", "/Library/LaunchDaemons/",
                    str(Path.home() / "Library" / "LaunchAgents") + "/")

    def remove_dead_helpers(self, app_group: str) -> str:
        """Remove helpers whose program is gone (left behind by a deleted app).

        Only launchd plists in the LaunchAgents/LaunchDaemons folders, and only
        ones whose program no longer exists. User ones are stopped and moved to
        Trash; system ones go through one macOS password dialog.
        """
        _log(f"remove_dead_helpers({app_group})")
        try:
            from localclean.maintenance.btm import read_btm, real_path
            rep = read_btm()
            if rep.error:
                return json.dumps({"success": False, "error": rep.error})
            paths = []
            for h in rep.dead_helpers():
                if rep.group_name(h) != str(app_group):
                    continue
                p = Path(real_path(h.url))
                if p.suffix == ".plist" and _inside(p, *self._HELPER_DIRS) and p.exists():
                    paths.append((p, h.name))
            if not paths:
                return json.dumps({"success": False, "error": "Nothing left behind to remove"})
            from localclean.uninstaller import needs_admin
            from localclean.maintenance.agents import bootout_user_agent
            from localclean.core.executor import TrashItem, execute_trash_plan
            user = [p for p, _ in paths if not needs_admin(p)]
            admin = [p for p, _ in paths if needs_admin(p)]
            errors, res = [], None
            if user:
                for p in user:
                    try:
                        import plistlib
                        label = plistlib.loads(p.read_bytes()).get("Label") or p.stem
                    except Exception:
                        label = p.stem
                    bootout_user_agent(label)
                res = execute_trash_plan(
                    [TrashItem(path=p, size_bytes=p.stat().st_size, category="dead_helper",
                               reason="Program no longer exists") for p in user],
                    dry_run=False, task_name="dead_helpers", force=True)
                errors += res.errors or []
            if admin:
                from localclean.protect import _admin_trash
                ok, msg = _admin_trash(admin, task_name="dead_helpers", result=res)
                if not ok:
                    errors.append(msg)
            still = [str(p) for p, _ in paths if p.exists()]
            return json.dumps({"success": True, "moved": len(paths) - len(still),
                               "total": len(paths), "still_present": still, "errors": errors})
        except Exception as e:
            _log(f"remove_dead_helpers error: {e}")
            return json.dumps({"success": False, "error": str(e)})

    def background_items(self) -> str:
        try:
            from localclean.maintenance.btm import read_btm, updater_label
            rep = read_btm()
            if rep.error:
                return json.dumps({"success": False, "error": rep.error})
            orphans = {id(i) for i in rep.orphans()}
            dead = {id(i) for i in rep.dead_helpers()}
            groups = []
            for app_name, helpers in rep.groups().items():
                rows = []
                for h in helpers:
                    rows.append({
                        "name": h.name,
                        "file": updater_label(h),
                        "kind": h.item_type.split(" (")[0],
                        "state": "off" if h.blocked else "on",
                        "updater": h.is_updater,
                        "missing": id(h) in orphans,
                        "dead": id(h) in dead,
                        "system": h.uid in ("-2", "0"),
                        "last_use": h.last_use,
                    })
                groups.append({
                    "app": app_name,
                    "helpers": rows,
                    "on": sum(1 for r in rows if r["state"] == "on"),
                    "off": sum(1 for r in rows if r["state"] == "off"),
                    "updater_off": any(r["updater"] and r["state"] == "off" for r in rows),
                    "missing": sum(1 for r in rows if r["missing"]),
                    "dead": sum(1 for r in rows if r["dead"]),
                })
            groups.sort(key=lambda g: (not g["dead"], not g["updater_off"], -len(g["helpers"]), g["app"].lower()))
            return json.dumps({
                "success": True,
                "running": len(rep.enabled),
                "switched_off": len(rep.blocked),
                "groups": groups,
                "leftovers": [i.name for i in rep.leftover_hints],
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    def trash_files(self, paths) -> str:
        """Trash selected large files. Home folders only."""
        _log(f"trash_files n={len(paths) if isinstance(paths, list) else 0}")
        try:
            if not isinstance(paths, list) or not paths:
                return json.dumps({"success": False, "error": "No files selected"})
            # Strictly inside these folders: never the folder itself, and
            # no "~/DownloadsOld" sneaking past a prefix match.
            allowed = [Path.home() / n for n in
                       ("Downloads", "Desktop", "Documents", "Movies", "Pictures", "Music")]
            from localclean.core.executor import TrashItem, execute_trash_plan
            items = []
            for raw in paths:
                p = Path(str(raw)).expanduser().resolve()
                if not _inside(p, *allowed):
                    continue
                if not p.exists():
                    continue
                try:
                    size = p.stat().st_size if p.is_file() else 0
                except OSError:
                    size = 0
                items.append(TrashItem(
                    path=p, size_bytes=size,
                    category="large_files", reason="Selected in dashboard",
                ))
            if not items:
                return json.dumps({"success": False, "error": "No allowed files (home folders only)"})
            result = execute_trash_plan(
                items, dry_run=False, task_name="large_files", force=True,
            )
            return json.dumps({
                "success": True,
                "moved": result.items_moved,
                "errors": result.errors,
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})


def launch_dashboard(width: int = 980, height: int = 820, tab: str = "overview"):
    try:
        import webview
    except ImportError:
        print("pywebview not installed. Run:")
        print(f"  {PROJECT_DIR / '.venv' / 'bin' / 'pip'} install pywebview")
        sys.exit(1)

    if not HTML_FILE.exists():
        print(f"dashboard.html not found at: {HTML_FILE}")
        sys.exit(1)

    from localclean import __version__

    api    = DashboardApi()
    _log(f"=== Dashboard launched (v{__version__}) ===")

    # Read HTML at runtime and pass as html= — avoids WebKit file:// caching
    # serving stale versions of dashboard.html after edits
    from localclean.menubar_status import DASHBOARD_TABS
    if tab not in DASHBOARD_TABS:
        tab = "overview"
    html_content = (HTML_FILE.read_text(encoding="utf-8")
                    .replace("__LC_VERSION__", __version__)
                    .replace("__LC_TAB__", tab))

    window = webview.create_window(
        title="localclean",
        html=html_content,
        js_api=api,
        width=width,
        height=height,
        min_size=(700, 500),
        background_color="#1c1c1e",
        easy_drag=False,
    )
    webview.start(debug=False)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="localclean dashboard")
    ap.add_argument("--tab", default="overview", help="tab to open on: updates, agents, files, …")
    launch_dashboard(tab=ap.parse_args().tab)
