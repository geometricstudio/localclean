"""Removal safety: never lose a file, never call a working helper dead,
never take another app's files. The password dialog is replaced by a plain
shell, so the real `mv` commands run against a temporary home folder.
"""

import json
import os
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localclean import protect, uninstaller
from localclean.core import executor, restore
from localclean.core.paths import EXISTS, GONE, UNKNOWN, path_state
from localclean.maintenance.btm import BtmItem, BtmReport
from localclean.uninstaller import AppInfo, find_leftovers

_REAL_RUN = subprocess.run


def _as_admin(cmd, **kw):
    """Stand-in for osascript: undo the AppleScript quoting, run the shell line."""
    if cmd[0] != "osascript":
        return subprocess.CompletedProcess(cmd, 1, "", "")
    text = cmd[2][len('do shell script "'):-len('" with administrator privileges')]
    shell = text.replace('\\"', '"').replace("\\\\", "\\").replace("/bin/launchctl", "false")
    return _REAL_RUN(["/bin/sh", "-c", shell], capture_output=True, text=True)


class _Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.trash = self.home / ".Trash"
        self.trash.mkdir()
        self.reports = self.home / "reports"
        self.reports.mkdir()
        for p in (patch("pathlib.Path.home", return_value=self.home),
                  patch.object(executor, "_get_report_dir", lambda: self.reports),
                  patch.object(uninstaller, "_SYSTEM_LIBRARY", self.home / "SystemLibrary")):
            p.start()
            self.addCleanup(p.stop)

    def file(self, rel, text="x"):
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text) if isinstance(text, bytes) else p.write_text(text)
        return p

    def agent(self, rel, **data):
        return self.file(rel, plistlib.dumps(data))


class AdminTrashTests(_Home):
    def admin(self, items, **kw):
        with patch.object(protect.subprocess, "run", side_effect=_as_admin):
            return protect._admin_trash(items, **kw)

    def test_same_names_both_survive(self):
        items = [self.file("A/com.x.plist", "one"), self.file("B/com.x.plist", "two"),
                 self.file("C/COM.X.plist", "three")]
        (self.trash / "com.x.plist").write_text("already here")
        ok, msg = self.admin(items)
        self.assertTrue(ok, msg)
        self.assertEqual(sorted(p.read_text() for p in self.trash.iterdir()), ["already here", "one", "three", "two"])

    def test_awkward_names_move_intact(self):
        p = self.file("A/Café \"x\" $(touch pwned) 'y'; z.txt", "ok")
        self.assertTrue(self.admin([p])[0])
        self.assertEqual((self.trash / p.name).read_text(), "ok")
        self.assertFalse(Path("pwned").exists())

    @unittest.skipIf(os.getuid() == 0, "root ignores folder permissions")
    def test_one_failure_is_reported_and_the_rest_recorded(self):
        stuck, fine = self.file("Locked/stuck"), self.file("B/fine")
        stuck.parent.chmod(0o500)
        self.addCleanup(stuck.parent.chmod, 0o700)
        ok, msg = self.admin([stuck, fine])
        self.assertFalse(ok)
        self.assertIn("1 of 2", msg)
        report = json.loads(next(self.reports.glob("*.json")).read_text())
        self.assertEqual([i["path"] for i in report["items"]], [str(fine)])

    def test_cancelled_dialog_moves_and_records_nothing(self):
        p = self.file("A/x")
        cancelled = subprocess.CompletedProcess([], 1, "", "execution error: User canceled. (-128)")
        with patch.object(protect.subprocess, "run", return_value=cancelled):
            ok, msg = protect._admin_trash([p])
        self.assertFalse(ok)
        self.assertIn("cancelled", msg)
        self.assertTrue(p.exists())
        self.assertEqual(list(self.reports.iterdir()), [])

    def test_one_report_covers_the_whole_cleanup_and_undo_finds_it(self):
        mine, system = self.file("Mine/Foo"), self.file("System/Foo")

        def fake_trash(path):
            os.rename(path, self.trash / Path(path).name)
        with patch.object(executor, "send2trash", fake_trash), patch.object(executor, "TRASH_DIR", self.trash):
            result = executor.execute_trash_plan(
                [executor.TrashItem(mine, 1, "t")], dry_run=False, task_name="uninstall_a/b", force=True)
        self.assertTrue(self.admin([executor.TrashItem(system, 2, "t")], result=result)[0])
        files = list(self.reports.glob("*.json"))
        self.assertEqual(len(files), 1)
        data = json.loads(files[0].read_text())
        self.assertEqual(data["summary"]["items_moved"], 2)
        plan = restore.plan_restore(data["items"], self.trash)
        self.assertEqual([c.status for c in plan], ["found", "found"])
        for c in plan:
            restore.restore_one(c)
        self.assertTrue(mine.exists() and system.exists())

    def test_protect_counts_what_really_moved(self):
        p = self.file("A/x")
        hit = protect.ThreatHit("x", p, 1, "pua", "n", trashable=True)
        with patch.object(protect.os, "access", return_value=False), \
                patch.object(protect.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            moved, errors = protect.execute_protect(protect.ProtectReport(hits=[hit]))
        self.assertEqual(moved, 0)
        self.assertTrue(errors)


class GoneOrHiddenTests(_Home):
    def report(self, exe):
        plist = self.file("v.plist")
        return BtmReport(items=[BtmItem(name="V", item_type="daemon", disposition="", identifier="v",
                                        url=str(plist), executable=str(exe), enabled=True, uid="0")])

    @unittest.skipIf(os.getuid() == 0, "root ignores folder permissions")
    def test_program_in_unreadable_folder_is_not_left_behind(self):
        exe = self.file("Locked/daemon")
        exe.parent.chmod(0)
        self.addCleanup(exe.parent.chmod, 0o700)
        self.assertEqual(path_state(exe), UNKNOWN)
        self.assertEqual(self.report(exe).dead_helpers(), [])
        self.agent("Library/LaunchAgents/com.v.plist", Label="com.v", Program=str(exe))
        self.assertEqual([h.trashable for h in protect._unsigned_user_agents()], [False])

    def test_missing_program_is_left_behind(self):
        exe = self.home / "gone/daemon"
        self.assertEqual(path_state(exe), GONE)
        self.assertEqual(len(self.report(exe).dead_helpers()), 1)
        self.agent("Library/LaunchAgents/com.v.plist", Label="com.v", Program=str(exe))
        self.assertEqual([h.trashable for h in protect._unsigned_user_agents()], [True])

    def test_disconnected_disk_is_not_gone(self):
        self.assertEqual(path_state("/Volumes/Not Connected 4711/App.app"), UNKNOWN)
        self.assertEqual(path_state(self.home), EXISTS)

    def test_program_given_by_name_only(self):
        self.agent("Library/LaunchAgents/ok.plist", Label="ok", ProgramArguments=["sh", "-c", "true"])
        self.agent("Library/LaunchAgents/odd.plist", Label="odd", ProgramArguments=["no-such-tool-4711"])
        with patch.object(protect.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            hits = protect._unsigned_user_agents()
        self.assertEqual([(h.path.stem, h.trashable) for h in hits], [("odd", False)])


class UninstallMatchTests(_Home):
    def found(self, info):
        return {str(p.relative_to(self.home)) for p in find_leftovers(info)}

    def test_takes_the_apps_own_files_only(self):
        app = self.home / "Applications/Arc.app"
        mine = {
            "Library/Application Support/Arc",
            "Library/Caches/company.thebrowser.Browser",
            "Library/Preferences/company.thebrowser.Browser.plist",
            "Library/Group Containers/ABCDE.company.thebrowser.Browser.shared",
            "Library/LaunchAgents/starts-arc.plist",
            "SystemLibrary/LaunchDaemons/company.thebrowser.Browser.helper.plist",
            "SystemLibrary/PrivilegedHelperTools/company.thebrowser.Browser.helper",
        }
        helper = self.file("SystemLibrary/PrivilegedHelperTools/company.thebrowser.Browser.helper")
        self.agent("Library/LaunchAgents/starts-arc.plist", Label="x",
                   ProgramArguments=["/bin/sh", "-c", f"'{app}/Contents/MacOS/Arc' --bg"])
        self.agent("SystemLibrary/LaunchDaemons/company.thebrowser.Browser.helper.plist",
                   Label="company.thebrowser.Browser.helper", Program=str(helper))
        for rel in mine | {
            "Library/Application Support/Archive Photos/a",
            "Library/Application Support/Other/Arc/a",
            "Library/Caches/com.other.Archiver",
            "Library/Caches/company.thebrowser.BrowserTwo",
            "Library/Preferences/com.apple.Search.plist",
        }:
            if not (self.home / rel).exists():
                self.file(rel)
        self.agent("Library/LaunchAgents/com.other.backup.plist", Label="com.other.backup",
                   ProgramArguments=["/opt/search/run"])
        self.assertEqual(self.found(AppInfo("Arc", app, "company.thebrowser.Browser", "Arc")), mine)

    def test_vendor_folder_one_level_down(self):
        for rel in ("Adobe/Photoshop/a", "Adobe/InDesign/a", "Blender/Photoshop/a"):
            self.file("Library/Application Support/" + rel)
        self.assertEqual(self.found(AppInfo("Photoshop", None, "com.adobe.Photoshop", "Photoshop")),
                         {"Library/Application Support/Adobe/Photoshop"})

    def test_shared_program_name_is_ignored(self):
        self.file("Library/Caches/electron/zip")
        self.assertEqual(self.found(AppInfo("Code", None, "com.microsoft.VSCode", "Electron")), set())

    def test_app_already_deleted_found_by_name(self):
        self.file("Library/Caches/com.macpaw.CleanMyMac5/a")
        self.file("Library/Application Support/CleanMyMac/a")
        self.file("Library/Application Support/CleanMyMachine/a")
        self.assertEqual(self.found(AppInfo("CleanMyMac", None, "CleanMyMac")),
                         {"Library/Caches/com.macpaw.CleanMyMac5", "Library/Application Support/CleanMyMac"})


if __name__ == "__main__":
    unittest.main()
