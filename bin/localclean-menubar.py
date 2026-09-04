#!/usr/bin/env python3
"""
Stealth Menu Bar Companion for localclean (Mac Mini focused)

Design goals (as requested):
- Starts completely hidden or with a minimal icon.
- Only appears or changes when there are actionable issues.
- Shows specific, clear indicators in the menu.
- All real work is done by calling the existing safe `localclean` CLI.
- Very lightweight (rumps + simple polling).

How it works:
- Every 60 seconds it quietly runs `localclean health`.
- If the health score is good AND no major issues → the menu bar icon is hidden.
- If score drops, uptime is high, memory pressure, too many agents, etc. → icon appears with a clear visual signal.
- Click the icon → see exactly what’s wrong + direct safe action buttons.

Usage:
    cd ~/Projects/localclean
    source .venv/bin/activate
    python3 bin/localclean-menubar.py

To run at login (recommended):
    See instructions at the bottom of this file.
"""

import subprocess
import re
import threading
from pathlib import Path

import rumps


class LocalCleanMenubar(rumps.App):
    def __init__(self):
        super(LocalCleanMenubar, self).__init__(
            "localclean",
            icon=None,           # We control visibility manually
            title="",            # Hidden by default
            quit_button="Quit localclean"
        )

        # We will completely rebuild the menu when issues appear
        self.menu = []

        # Start checking status
        rumps.Timer(self.check_status, 60).start()
        self.check_status(None)  # initial check

    # ------------------------------------------------------------------
    # Status checking
    # ------------------------------------------------------------------
    def check_status(self, _):
        """Quietly check health and decide whether to show the icon."""
        try:
            project_dir = Path(self._get_project_dir())
            venv_python = project_dir / ".venv" / "bin" / "python"
            cli_script = project_dir / "localclean.py"

            result = subprocess.run(
                [str(venv_python), str(cli_script), "health"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            output = (result.stdout or "") + "\n" + (result.stderr or "")

            score = self._parse_health_score(output)
            issues = self._detect_issues(output, score)

            if issues:
                self._show_icon_with_issues(issues, score)
            else:
                self._hide_icon()

        except Exception as e:
            # Keep it stealthy — only log to console
            print(f"[localclean-menubar] Status check error: {e}")

    def _parse_health_score(self, output: str) -> int:
        match = re.search(r"Health Score:\s*(\d+)/100", output)
        return int(match.group(1)) if match else 100

    def _detect_issues(self, output: str, score: int) -> list[str]:
        """Return a list of human-readable issues."""
        issues = []

        if score < 70:
            issues.append(f"Overall health low ({score}/100)")

        # Uptime — health prints "N days"
        match = re.search(r"Uptime[^\n]*?(\d+)\s*days", output, re.IGNORECASE)
        if match and int(match.group(1)) >= 10:
            issues.append(f"Uptime {match.group(1)} days — restart recommended")

        # Memory — swap/compressor pressure, not Apple free %
        if re.search(r"Memory[^\n]*(CRITICAL|HIGH)", output):
            issues.append("Memory pressure elevated (swap/compressor)")

        # Sleep prevention / external drives
        if "blockers" in output.lower() or "externalmedia" in output.lower() or "preventing sleep" in output.lower():
            if re.search(r"Sleep[^\n]*(❌|⚠️|bad|warn|\d+ blockers)", output, re.IGNORECASE):
                issues.append("External drives or processes blocking sleep")

        # Launch agents
        match = re.search(r"(\d+)\s*user agents", output, re.IGNORECASE)
        if match and int(match.group(1)) > 7:
            issues.append(f"{match.group(1)} background Launch Agents active")

        # Storage
        if "storage" in output.lower() and ("❌" in output or "low" in output.lower()):
            issues.append("Storage space getting low")

        # Specific cache visibility (Safari, Adobe, etc.)
        try:
            project_dir = Path(self._get_project_dir())
            venv_python = project_dir / ".venv" / "bin" / "python"
            cli = project_dir / "localclean.py"

            # Quick size check for browser + adobe caches
            cache_result = subprocess.run(
                [str(venv_python), str(cli), "memory"],
                capture_output=True, text=True, timeout=8, cwd=str(project_dir)
            )
            cache_out = cache_result.stdout.lower()

            if "browser" in cache_out and any(x in cache_out for x in ["mb", "gb"]):
                issues.append("Browser caches (Safari/Chrome/etc.) may need cleaning")
            if "adobe" in cache_out and any(x in cache_out for x in ["mb", "gb"]):
                issues.append("Adobe caches may need cleaning")
        except Exception:
            pass

        return issues

    # ------------------------------------------------------------------
    # Icon visibility & menu
    # ------------------------------------------------------------------
    def _hide_icon(self):
        """Go completely stealth."""
        self.icon = None
        self.title = ""

    def _show_icon_with_issues(self, issues: list[str], score: int):
        """Make the icon visible with ONE clean visual signal.
        Only the status symbol shows in the menu bar (no rocket icon).
        """
        # Choose a single, clear indicator
        if score < 55 or len(issues) >= 3:
            indicator = "🔴"
        elif score < 70:
            indicator = "🟡"
        else:
            indicator = "🟠"

        self.title = indicator
        self.icon = None   # Force single indicator only

        # Build a clean, visual, scannable menu focused on specific cleanups
        menu_items = [
            rumps.MenuItem(f"Mac Mini Health: {score}/100"),
            None,
        ]

        # Issues section
        menu_items.append(rumps.MenuItem("Issues:"))
        for issue in issues:
            menu_items.append(rumps.MenuItem(f"   {issue}"))

        menu_items.append(None)

        # === Specific cache cleanups the user wants to see ===
        menu_items.append(rumps.MenuItem("Caches to Clean:"))
        menu_items.append(rumps.MenuItem("   🧹 Safari / Chrome / Browser caches", callback=self.run_browser_caches))
        menu_items.append(rumps.MenuItem("   🎨 Adobe caches (Photoshop, etc.)", callback=self.run_adobe_caches))

        menu_items.append(None)

        # Dashboard
        menu_items.append(rumps.MenuItem("   📊 Open Dashboard", callback=self.open_dashboard))

        menu_items.append(None)

        # Other quick actions
        menu_items.append(rumps.MenuItem("Other Actions:"))
        menu_items.append(rumps.MenuItem("   ✨ Full Smoothness Tune", callback=self.run_smooth))
        menu_items.append(rumps.MenuItem("   🔍 Full Diagnostics", callback=self.open_diagnostics))
        menu_items.append(rumps.MenuItem("   ⚙️ Review Launch Agents", callback=self.run_agents))

        menu_items.append(None)
        menu_items.append(rumps.MenuItem("Quit localclean", callback=self.quit_app))

        self.menu.clear()
        for item in menu_items:
            self.menu.add(item)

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
        """Launch the localclean dashboard window in a background thread."""
        def _launch():
            try:
                project_dir = self._get_project_dir()
                venv_python = Path(project_dir) / ".venv" / "bin" / "python"
                dashboard = Path(project_dir) / "bin" / "localclean-dashboard.py"
                subprocess.Popen(
                    [str(venv_python), str(dashboard)],
                    cwd=project_dir,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as e:
                rumps.alert(title="Dashboard Error", message=str(e))
        threading.Thread(target=_launch, daemon=True).start()

    def run_full_check(self, _):
        self._open_in_terminal("localclean check")

    def run_smooth(self, _):
        self._open_in_terminal("localclean smooth --execute")

    def run_memory_relief(self, _):
        self._open_in_terminal("localclean memory --relieve")

    def run_agents(self, _):
        self._open_in_terminal("localclean agents")

    def open_diagnostics(self, _):
        self._open_in_terminal("localclean diagnostics")

    # These two still use the old helper for now (they are lighter)
    # If you want them in Terminal too, we can change them easily.

    # === New specific cache actions the user asked for ===
    def run_browser_caches(self, _):
        # Open Terminal with the safe command so it doesn't freeze the menu bar
        self._open_in_terminal("localclean memory --relieve   # or clean --category browser_caches")

    def run_adobe_caches(self, _):
        self._open_in_terminal("localclean maintain --tasks adobe --execute")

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
        return str(Path(__file__).resolve().parent.parent)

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
# - Single indicator (🔴 / 🟡 / 🟠) appears only when there are real issues — stealth by default.
# - Menu now has a clear "Caches to Clean" section with Safari/Chrome and Adobe items.
# - Clicking detailed actions (Diagnostics, Launch Agents, etc.) opens Terminal with a working command
#   so you get nice formatted output instead of broken tables in popups.
# - The Terminal command activates the venv automatically — no more "command not found".
# - Everything stays 100% safe and explicit (same as using the CLI directly).
# ======================================================================