"""Dashboard API: uninstall honesty, vendor uninstallers, Background Items, input checks."""

import importlib.util
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localclean.core.executor import TrashItem
from localclean.maintenance.btm import BtmReport, parse_dumpbtm
from localclean.uninstaller import AppInfo, find_vendor_uninstaller, split_admin_items

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("lc_dashboard", ROOT / "bin" / "localclean-dashboard.py")
dash = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dash)


class UninstallerHelperTests(unittest.TestCase):
    def test_split_admin_items(self):
        with tempfile.TemporaryDirectory() as d:
            mine = Path(d) / "mine.plist"
            mine.write_text("x")
            locked_dir = Path(d) / "locked"
            locked_dir.mkdir()
            theirs = locked_dir / "theirs.plist"
            theirs.write_text("x")
            os.chmod(locked_dir, stat.S_IRUSR | stat.S_IXUSR)
            try:
                user, admin = split_admin_items([
                    TrashItem(path=mine, size_bytes=1, category="t"),
                    TrashItem(path=theirs, size_bytes=1, category="t"),
                ])
            finally:
                os.chmod(locked_dir, stat.S_IRWXU)
        self.assertEqual([i.path.name for i in user], ["mine.plist"])
        self.assertEqual([i.path.name for i in admin], ["theirs.plist"])

    def test_vendor_uninstaller_next_to_app_in_its_folder(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "Maxon Cinema 4D 2024"
            app = folder / "Cinema 4D.app"
            (app / "Contents").mkdir(parents=True)
            unin = folder / "Maxon Cinema 4D Uninstaller.app"
            unin.mkdir()
            found = find_vendor_uninstaller(AppInfo(name="Cinema 4D", path=app, bundle_id="net.maxon.cinema4d"))
        self.assertEqual(found, unin)

    def test_unrelated_uninstaller_not_matched(self):
        with tempfile.TemporaryDirectory() as d:
            apps = Path(d)
            app = apps / "Zoom.app"
            (app / "Contents").mkdir(parents=True)
            (apps / "Uninstall Citrix Workspace.app").mkdir()
            found = find_vendor_uninstaller(AppInfo(name="Zoom", path=app, bundle_id="us.zoom.xos"),
                                            applications=apps, support=apps / "none")
        self.assertIsNone(found)

    def test_uninstaller_in_application_support(self):
        with tempfile.TemporaryDirectory() as d:
            apps = Path(d) / "Applications"
            app = apps / "Citrix Workspace.app"
            (app / "Contents").mkdir(parents=True)
            support = Path(d) / "Support"
            unin = support / "Citrix Receiver" / "Uninstall Citrix Workspace.app"
            unin.mkdir(parents=True)
            found = find_vendor_uninstaller(
                AppInfo(name="Citrix Workspace", path=app, bundle_id="com.citrix.receiver.nomas"),
                applications=apps, support=support)
        self.assertEqual(found, unin)


class VendorFolderInLibraryTests(unittest.TestCase):
    def test_citrix_uninstaller_under_library_vendor_folder(self):
        # Real location on macOS 27: /Library/Citrix Workspace/Uninstaller/Uninstall Citrix Workspace.app
        with tempfile.TemporaryDirectory() as d:
            apps = Path(d) / "Applications"
            app = apps / "Citrix Workspace.app"
            (app / "Contents").mkdir(parents=True)
            library = Path(d) / "Library"
            unin = library / "Citrix Workspace" / "Uninstaller" / "Uninstall Citrix Workspace.app"
            unin.mkdir(parents=True)
            (library / "Zoom" / "Uninstall Zoom.app").mkdir(parents=True)
            found = find_vendor_uninstaller(
                AppInfo(name="Citrix Workspace", path=app, bundle_id="com.citrix.receiver.nomas"),
                applications=apps, support=library / "Application Support", library=library)
        self.assertEqual(found, unin)


SAMPLE = """
========================
 Records for UID 501 : 1
========================
 #1:
                 Name: Citrix Workspace
                 Type: app (0x2)
          Disposition: [disabled, allowed, not notified] (0x2)
           Identifier: 2.com.citrix.receiver.nomas
                  URL: /Applications/Citrix Workspace.app
 #2:
                 Name: Citrix Workspace
       Developer Name: Citrix Workspace
                 Type: legacy agent (0x10008)
          Disposition: [enabled, disallowed, not notified] (0xb)
           Identifier: 8.com.citrix.ctxworkspaceupdater
                  URL: /Library/LaunchAgents/com.citrix.ctxworkspaceupdater.plist
    Parent Identifier: 2.com.citrix.receiver.nomas
 #3:
                 Name: Zoom
       Developer Name: Zoom
                 Type: legacy agent (0x10008)
          Disposition: [enabled, allowed, notified] (0xb)
           Identifier: 8.us.zoom.updater
                  URL: /Library/LaunchAgents/us.zoom.updater.plist
"""


class DashboardApiTests(unittest.TestCase):
    def setUp(self):
        self.api = dash.DashboardApi()

    def test_privacy_dry_run_in_terminal_only_ever_runs_the_dry_run(self):
        import subprocess as sp
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return sp.CompletedProcess(cmd, 0, "", "")
        with tempfile.TemporaryDirectory() as d:
            res = json.loads(self.api.privacy_dry_run_in_terminal(folder=Path(d), run=run))
            script = Path(d) / "privacy-dry-run.command"
            text = script.read_text()
            self.assertTrue(os.access(script, os.X_OK))
        self.assertTrue(res["success"])
        self.assertEqual(calls, [["open", "-a", "Terminal", str(script)]])
        self.assertTrue(text.rstrip().endswith("localclean privacy"))
        self.assertNotIn("--execute", text)

    def test_network_report_is_json_and_counts_as_looked(self):
        from localclean.core import netwatch
        rep = netwatch.NetReport(watching_since=1.0, learning_until=None, last_sample=2.0,
                                 hours_covered=1.0, new=[("App", "x.com", 5.0)])
        with patch("localclean.core.netwatch.look", return_value=(rep, "")) as look:
            d = json.loads(self.api.network_report())
        look.assert_called_once()
        self.assertTrue(d["success"])
        self.assertEqual(d["new"][0]["dest"], "x.com")

    def test_background_items_groups_and_flags_updater_off(self):
        rep = BtmReport(items=parse_dumpbtm(SAMPLE), current_uid="501")
        with patch("localclean.maintenance.btm.read_btm", return_value=rep), \
                patch("localclean.maintenance.btm.os.path.exists", return_value=True):
            d = json.loads(self.api.background_items())
        self.assertTrue(d["success"])
        self.assertEqual((d["running"], d["switched_off"]), (1, 1))
        first = d["groups"][0]
        self.assertEqual(first["app"], "Citrix Workspace")
        self.assertTrue(first["updater_off"])

    def test_reveal_and_open_uninstaller_refuse_odd_paths(self):
        self.assertFalse(json.loads(self.api.reveal("/etc/passwd"))["success"])
        self.assertFalse(json.loads(self.api.open_uninstaller("/Applications/Safari.app"))["success"])
        self.assertFalse(json.loads(self.api.open_settings("anything"))["success"])

    def test_open_update_page_refuses_odd_paths(self):
        self.assertFalse(json.loads(self.api.open_update_page("/etc/passwd"))["success"])
        self.assertFalse(json.loads(self.api.open_update_page("/Applications/Nope 9.app"))["success"])

    def test_execute_only_runs_allowlisted_subcommands(self):
        with patch.object(dash.subprocess, "run") as run:
            for cmd in ("localclean undo --force", "localclean uninstall Zoom --execute",
                        "localclean", "rm -rf ~", "localcleanx clean", "  "):
                d = json.loads(self.api.execute(cmd))
                self.assertFalse(d["success"], cmd)
            run.assert_not_called()

    def test_execute_adds_force_only_for_prompting_subcommands(self):
        import subprocess as sp
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            return sp.CompletedProcess(cmd, 0, "ok", "")
        with patch.object(dash.subprocess, "run", side_effect=run):
            self.api.execute("localclean clean --category ds_store --execute")
            self.api.execute("localclean space")
        self.assertIn("--force", seen[0])
        self.assertNotIn("--force", seen[1])

    def test_inside_is_strict_and_resolves_dotdot(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "Downloads"
            (root / "a").mkdir(parents=True)
            (Path(d) / "DownloadsOld").mkdir()
            self.assertTrue(dash._inside(root / "a", root))
            self.assertFalse(dash._inside(root, root))
            self.assertFalse(dash._inside(Path(d) / "DownloadsOld", root))
            self.assertFalse(dash._inside(root / ".." / "DownloadsOld", root))

    def test_trash_files_never_trashes_a_whole_home_folder(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / "Documents").mkdir()
            (home / "DocumentsOld").mkdir()
            with patch.object(dash.Path, "home", return_value=home), \
                    patch("localclean.core.executor.execute_trash_plan") as ex:
                d1 = json.loads(self.api.trash_files([str(home / "Documents"),
                                                       str(home / "DocumentsOld"),
                                                       str(home / "Documents" / ".." / "DocumentsOld")]))
            ex.assert_not_called()
        self.assertFalse(d1["success"])

    def test_reveal_refuses_dotdot_escape(self):
        self.assertFalse(json.loads(self.api.reveal("/Applications/../etc/passwd"))["success"])

    def test_dashboard_js_escapes_quotes_in_onclick_values(self):
        html = (ROOT / "bin" / "dashboard.html").read_text()
        start = html.index("function esc(s)")
        end = html.index("function findingCard")
        block = html[start:end]
        # escJs output is HTML-escaped, so a " in a name can't end the attribute.
        self.assertIn("return esc(js);", block)
        self.assertIn("&#39;", block)

    def test_brew_upgrade_rejects_bad_names(self):
        self.assertFalse(json.loads(self.api.brew_upgrade("zoom; rm -rf ~", "cask"))["success"])

    def test_uninstall_reports_what_is_still_there(self):
        with tempfile.TemporaryDirectory() as d:
            mine = Path(d) / "cache"
            mine.mkdir()
            locked = Path(d) / "sys"
            locked.mkdir()
            daemon = locked / "com.example.daemon.plist"
            daemon.write_text("x")
            os.chmod(locked, stat.S_IRUSR | stat.S_IXUSR)
            plan = [TrashItem(path=mine, size_bytes=1, category="t"),
                    TrashItem(path=daemon, size_bytes=1, category="t")]

            class R:
                items_moved = 1
                errors = []
                report_path = ""

            def fake_exec(items, **kw):
                for i in items:
                    i.path.rmdir()
                return R()

            try:
                with patch.object(dash.DashboardApi, "_uninstall_plan",
                                  return_value=(AppInfo(name="Example"), plan)), \
                        patch("localclean.core.executor.execute_trash_plan", side_effect=fake_exec):
                    d = json.loads(self.api.uninstall_app("/Applications/Example.app", False, False))
            finally:
                os.chmod(locked, stat.S_IRWXU)
        self.assertEqual((d["moved"], d["total"], d["skipped_admin"]), (1, 2, 1))
        self.assertEqual(len(d["still_present"]), 1)


if __name__ == "__main__":
    unittest.main()
