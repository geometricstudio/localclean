"""
Stealth Menu Bar Companion for localclean (Mac Mini focused)

- Hidden until something needs attention; then one dot: 🔴 red issue, 🟡 amber
  issue or a cache worth cleaning.
- Every 60 s it runs `python -m localclean.menubar_status` in the background —
  the same health results the dashboard uses (compute_health), as JSON — so
  the menu never freezes and never depends on printed wording.
- Each issue in the menu is clickable: it opens the dashboard tab that fixes
  it, a read-only Terminal view, or a dialog with the suggested action.
- Cache clean-ups appear only when that cache is over 1 GB (sizes are
  re-measured every 30 minutes, or on "Check now").
- All real work is still done by the existing safe `localclean` CLI.

Usage:
    cd ~/Projects/localclean
    source .venv/bin/activate
    python3 bin/localclean-menubar.py

To run at login: see the instructions at the bottom of this file.
"""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

_PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(_PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(_PROJECT_DIR))

from localclean.menubar_actions import (
    adobe_caches_command,
    agents_command,
    browser_caches_command,
    diagnostics_command,
    issue_terminal_actions,
    memory_relief_command,
    smooth_command,
)
from localclean.menubar_status import (
    big_caches,
    human,
    indicator,
    issues_from_status,
    notes_from_status,
)

import rumps

CHECK_EVERY_S = 60
CACHE_EVERY_S = 30 * 60
STATUS_TIMEOUT_S = 90


class LocalCleanMenubar(rumps.App):
    def __init__(self):
        super(LocalCleanMenubar, self).__init__(
            "localclean",
            icon=None,           # We control visibility manually
            title="",            # Hidden by default
            quit_button=None,    # Our own Quit item lives in the rebuilt menu
        )
        self.menu = []

        self._lock = threading.Lock()
        self._busy = False
        self._pending = None          # finished status waiting for the main thread
        self._caches = {}             # last measured cache sizes
        self._caches_at = 0.0
        self._force_caches = False

        # Main-thread timers: one starts background checks, one applies results.
        rumps.Timer(self.check_status, CHECK_EVERY_S).start()
        rumps.Timer(self._apply_pending, 2).start()
        self.check_status(None)

    # ------------------------------------------------------------------
    # Status checking (background thread → main thread)
    # ------------------------------------------------------------------
    def check_status(self, _):
        with self._lock:
            if self._busy:
                return
            self._busy = True
        want_caches = self._force_caches or (time.time() - self._caches_at) > CACHE_EVERY_S
        self._force_caches = False
        threading.Thread(target=self._collect, args=(want_caches,), daemon=True).start()

    def _collect(self, want_caches: bool):
        status = None
        try:
            project_dir = Path(self._get_project_dir())
            venv_python = project_dir / ".venv" / "bin" / "python"
            cmd = [str(venv_python), "-m", "localclean.menubar_status"]
            if want_caches:
                cmd.append("--caches")
            r = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=STATUS_TIMEOUT_S, cwd=str(project_dir))
            status = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else None
            if status is None or status.get("error"):
                print(f"[localclean-menubar] status error: {(status or {}).get('error') or r.stderr[-300:]}")
                status = None
        except Exception as e:
            print(f"[localclean-menubar] Status check error: {e}")
        with self._lock:
            if status is not None:
                self._pending = status
            self._busy = False

    def _apply_pending(self, _):
        with self._lock:
            status, self._pending = self._pending, None
        if status is None:
            return
        if status.get("caches") is not None:
            self._caches = status["caches"]
            self._caches_at = time.time()
        issues = issues_from_status(status)
        caches = big_caches(self._caches)
        dot = indicator(issues, caches)
        if dot:
            self._show_menu(status, issues, caches, dot)
        else:
            self._hide_icon()

    # ------------------------------------------------------------------
    # Icon visibility & menu
    # ------------------------------------------------------------------
    def _hide_icon(self):
        """Go completely stealth."""
        self.icon = None
        self.title = ""

    def _show_menu(self, status: dict, issues, caches: dict, dot: str):
        self.title = dot
        self.icon = None

        items = [
            rumps.MenuItem(f"Mac Mini Health: {status.get('score', '?')}/100 · {status.get('label', '')}"),
            rumps.MenuItem(f"Checked {status.get('checked_at', '?')}"),
            None,
        ]

        if issues:
            items.append(rumps.MenuItem("Needs attention:"))
            for issue in issues:
                mark = "🔴" if issue.status == "bad" else "🟡"
                items.append(rumps.MenuItem(f"   {mark} {issue.text}",
                                            callback=self._issue_callback(issue)))
            items.append(None)

        notes = notes_from_status(status)
        if notes:
            for note in notes:
                items.append(rumps.MenuItem(f"   ℹ️ {note.text}", callback=self._issue_callback(note)))
            items.append(None)

        if caches:
            items.append(rumps.MenuItem("Caches to clean:"))
            if "browser" in caches:
                items.append(rumps.MenuItem(f"   🧹 Browser caches ({human(caches['browser'])})",
                                            callback=self.run_browser_caches))
            if "adobe" in caches:
                items.append(rumps.MenuItem(f"   🎨 Adobe caches ({human(caches['adobe'])})",
                                            callback=self.run_adobe_caches))
            items.append(None)

        items.append(rumps.MenuItem("   📊 Open Dashboard", callback=self.open_dashboard))
        items.append(rumps.MenuItem("   🔄 Check now", callback=self.check_now))
        items.append(None)

        items.append(rumps.MenuItem("Other actions:"))
        items.append(rumps.MenuItem("   ✨ Full Smoothness Tune", callback=self.run_smooth))
        items.append(rumps.MenuItem("   🧠 Relieve memory pressure", callback=self.run_memory_relief))
        items.append(rumps.MenuItem("   🔍 Full Diagnostics", callback=self.open_diagnostics))
        items.append(rumps.MenuItem("   ⚙️ Review Launch Agents", callback=self.run_agents))

        items.append(None)
        items.append(rumps.MenuItem("Quit localclean", callback=self.quit_app))

        self.menu.clear()
        for item in items:
            self.menu.add(item)

    def _issue_callback(self, issue):
        def _cb(_):
            action = issue.action
            if action.startswith("tab:"):
                self._launch_dashboard(action[4:])
            elif action.startswith("term:") and action[5:] in issue_terminal_actions():
                self._open_in_terminal(issue_terminal_actions()[action[5:]])
            else:
                rumps.alert(title=issue.area, message=issue.detail or issue.text)
        return _cb

    def check_now(self, _):
        self._force_caches = True
        self.check_status(None)

    # ------------------------------------------------------------------
    # Actions (all delegate to the real CLI)
    # ------------------------------------------------------------------
    def _run_localclean(self, args: list[str], window_title: str):
        try:
            project_dir = Path(self._get_project_dir())
            venv_python = project_dir / ".venv" / "bin" / "python"
            cli_script = project_dir / "localclean.py"

            result = subprocess.run(
                [str(venv_python), str(cli_script)] + args,
                capture_output=True,
                text=True,
                timeout=45,
            )
            output = (result.stdout or "") + "\n" + (result.stderr or "")
            rumps.alert(title=window_title, message=output[:2200] or "Done.")
        except Exception as e:
            rumps.alert(title="Error", message=str(e))

    # === Updated actions: detailed views now open Terminal for nice formatting ===
    # This avoids ugly broken tables in popups.

    def open_dashboard(self, _):
        self._launch_dashboard("overview")

    def _launch_dashboard(self, tab: str):
        """Launch the localclean dashboard window, opening on `tab`."""
        def _launch():
            try:
                project_dir = self._get_project_dir()
                venv_python = Path(project_dir) / ".venv" / "bin" / "python"
                dashboard = Path(project_dir) / "bin" / "localclean-dashboard.py"
                subprocess.Popen(
                    [str(venv_python), str(dashboard), "--tab", tab],
                    cwd=project_dir,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as e:
                print(f"[localclean-menubar] Dashboard error: {e}")
        threading.Thread(target=_launch, daemon=True).start()

    def run_smooth(self, _):
        self._open_in_terminal(smooth_command())

    def run_memory_relief(self, _):
        self._open_in_terminal(memory_relief_command())

    def run_agents(self, _):
        self._open_in_terminal(agents_command())

    def open_diagnostics(self, _):
        self._open_in_terminal(diagnostics_command())

    def run_browser_caches(self, _):
        self._open_in_terminal(browser_caches_command())

    def run_adobe_caches(self, _):
        self._open_in_terminal(adobe_caches_command())

    def _open_in_terminal(self, command: str):
        """
        Robust Terminal opener.
        Escapes the command properly so AppleScript doesn't break on quotes.
        This should eliminate the syntax errors you're seeing.
        """
        try:
            project_dir = self._get_project_dir()
            # The full command we want to run in the shell
            shell_cmd = f'cd "{project_dir}" && source .venv/bin/activate && {command}'
            
            # Proper escaping for AppleScript double-quoted string
            # Escape backslashes first, then double quotes
            escaped = shell_cmd.replace('\\', '\\\\').replace('"', '\\"')
            
            script = f'''
            tell application "Terminal"
                activate
                do script "{escaped}"
            end tell
            '''
            subprocess.run(["osascript", "-e", script], timeout=5)
        except Exception as e:
            print(f"Failed to open Terminal: {e}")
            print("\nPlease run this manually in a new Terminal window:")
            print(f'cd "{project_dir}" && source .venv/bin/activate && {command}')

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _get_project_dir(self) -> str:
        return str(_PROJECT_DIR)

    def quit_app(self, _):
        rumps.quit_application()


if __name__ == "__main__":
    LocalCleanMenubar().run()


# ======================================================================
# SETUP INSTRUCTIONS (copy-paste these commands)
# ======================================================================
#
# 1. Test it manually first:
#    cd ~/Projects/localclean
#    source .venv/bin/activate
#    python3 bin/localclean-menubar.py
#
#    The icon should stay hidden until it detects issues.
#
# 2. Make it start automatically at login (recommended):
#
#    mkdir -p ~/Library/LaunchAgents
#    cp ~/Projects/localclean/bin/localclean-menubar.plist ~/Library/LaunchAgents/
#    launchctl load ~/Library/LaunchAgents/localclean-menubar.plist
#
#    To stop / unload it later:
#    launchctl unload ~/Library/LaunchAgents/localclean-menubar.plist
#
# 3. Double red dot / rocket icon problem:
#    The rocket is the default icon for running a .py file as a GUI app.
#    To get a clean single indicator:
#    - Right-click the rocket → Options → uncheck "Show in Dock"
#    - For a perfect menu-bar-only experience (no Dock icon at all), we need to bundle this as a proper .app later (py2app or Swift). For now the emoji in the title is the signal.
#
# Notes:
# - Single indicator (🔴 red issue / 🟡 amber issue or big cache) — stealth otherwise.
# - Issues are clickable; cache clean-ups only appear when a cache is over 1 GB.
# - Clicking detailed actions (Diagnostics, Launch Agents, etc.) opens Terminal with a working command
#   so you get nice formatted output instead of broken tables in popups.
# - The Terminal command activates the venv automatically — no more "command not found".
# - Everything stays 100% safe and explicit (same as using the CLI directly).
# ======================================================================