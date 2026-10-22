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
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
HTML_FILE   = Path(__file__).resolve().parent / "dashboard.html"
LOG_FILE    = Path.home() / "localclean" / "dashboard.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(PROJECT_DIR))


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
            venv_python = PROJECT_DIR / ".venv" / "bin" / "python"
            cli_script  = PROJECT_DIR / "localclean.py"

            result = subprocess.run(
                [str(venv_python), str(cli_script), "smartscan", "--json"],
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

    def execute(self, command: str) -> str:
        """Execute a localclean CLI command. Returns JSON with success/error."""
        _log(f"execute() called: {command}")
        try:
            if not command.strip().startswith("localclean"):
                return json.dumps({"success": False, "error": "Only localclean commands allowed"})

            venv_python = PROJECT_DIR / ".venv" / "bin" / "python"
            cli_script  = PROJECT_DIR / "localclean.py"
            args = command.strip().split()[1:]  # strip 'localclean' prefix

            # Add --force to clean/maintain/devclean/languages commands so the
            # GUI confirmation replaces the TTY prompt (no TTY in subprocess)
            if any(cmd in args for cmd in ["clean", "maintain", "devclean", "languages", "agents", "privacy", "protect"]):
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
                [str(venv_python), str(cli_script)] + args,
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

    def uninstall_app(self, identifier: str, also_remove_app: bool = False) -> str:
        """Move leftovers (and optionally the .app) to Trash. No System apps."""
        _log(f"uninstall_app({identifier}, also_remove_app={also_remove_app})")
        try:
            ident = str(identifier or "").strip()
            if not ident:
                return json.dumps({"success": False, "error": "No app specified"})
            if ident.startswith("/System/"):
                return json.dumps({"success": False, "error": "System apps cannot be uninstalled"})
            from localclean.uninstaller import get_app_info, build_uninstall_plan
            from localclean.core.executor import execute_trash_plan
            info = get_app_info(ident)
            if not info:
                return json.dumps({"success": False, "error": "App not found"})
            if info.path and str(info.path).startswith("/System/"):
                return json.dumps({"success": False, "error": "System apps cannot be uninstalled"})
            plan = build_uninstall_plan(info, include_app=bool(also_remove_app))
            if not plan:
                return json.dumps({
                    "success": True,
                    "moved": 0,
                    "message": "No leftovers found",
                })
            result = execute_trash_plan(
                plan, dry_run=False,
                task_name=f"uninstall_{info.name.lower().replace(' ', '_')}",
                force=True,
            )
            return json.dumps({
                "success": True,
                "moved": result.items_moved,
                "bytes": result.total_bytes_moved,
                "report": str(result.report_path or ""),
                "errors": result.errors,
            })
        except Exception as e:
            _log(f"uninstall_app error: {e}")
            return json.dumps({"success": False, "error": str(e)})

    def preview_uninstall(self, identifier: str, also_remove_app: bool = False) -> str:
        """Dry-run leftover list for the confirm modal."""
        try:
            from localclean.uninstaller import get_app_info, build_uninstall_plan
            from localclean.core.executor import human_size
            info = get_app_info(str(identifier or "").strip())
            if not info:
                return json.dumps({"success": False, "error": "App not found"})
            plan = build_uninstall_plan(info, include_app=bool(also_remove_app))
            return json.dumps({
                "success": True,
                "name": info.name,
                "count": len(plan),
                "bytes": sum(i.size_bytes for i in plan),
                "size": human_size(sum(i.size_bytes for i in plan)),
                "items": [str(i.path) for i in plan[:20]],
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    def trash_files(self, paths) -> str:
        """Trash selected large files. Home folders only."""
        _log(f"trash_files n={len(paths) if isinstance(paths, list) else 0}")
        try:
            if not isinstance(paths, list) or not paths:
                return json.dumps({"success": False, "error": "No files selected"})
            home = str(Path.home())
            allowed_prefix = (
                str(Path.home() / "Downloads"),
                str(Path.home() / "Desktop"),
                str(Path.home() / "Documents"),
                str(Path.home() / "Movies"),
                str(Path.home() / "Pictures"),
                str(Path.home() / "Music"),
            )
            from localclean.core.executor import TrashItem, execute_trash_plan
            items = []
            for raw in paths:
                p = Path(str(raw)).expanduser().resolve()
                s = str(p)
                if not s.startswith(home):
                    continue
                if not s.startswith(allowed_prefix):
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


def launch_dashboard(width: int = 980, height: int = 820):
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
    html_content = HTML_FILE.read_text(encoding="utf-8").replace("__LC_VERSION__", __version__)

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
    launch_dashboard()
