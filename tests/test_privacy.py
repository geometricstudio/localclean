"""Privacy sweep targets and plan (localclean.categories.privacy).

A fake home folder stands in for ~/Library, so nothing real is read or moved.
"""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localclean.categories import privacy as pv

LSFL = "Library/Application Support/com.apple.sharedfilelist"
BRAVE = "Library/Application Support/BraveSoftware/Brave-Browser/Default"


def touch(home: Path, rel: str, size: int = 10) -> Path:
    p = home / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    return p


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        env = patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        du = patch.object(pv, "run_du_size", lambda p, timeout=0: sum(
            f.stat().st_size for f in Path(p).rglob("*") if f.is_file()) if Path(p).is_dir() else None)
        du.start()
        self.addCleanup(du.stop)

    def keys(self, **kw):
        return {t.key: t for t in pv.collect_privacy_targets(**kw)}

    def test_saved_state_is_emptied_never_moved(self):
        touch(self.home, "Library/Saved Application State/com.example.app.savedState/data.data")
        touch(self.home, "Library/Saved Application State/com.other.savedState/w.plist")
        plan = pv.build_privacy_plan(excludes=[])
        folder = self.home / "Library/Saved Application State"
        paths = [i.path for i in plan]
        self.assertNotIn(folder, paths)
        self.assertEqual(sorted(p.name for p in paths), ["com.example.app.savedState", "com.other.savedState"])
        self.assertTrue(all(p.parent == folder for p in paths))

    def test_recent_items_sfl4_found(self):
        touch(self.home, f"{LSFL}/com.apple.LSSharedFileList.RecentDocuments.sfl4", 100)
        touch(self.home, f"{LSFL}/com.apple.LSSharedFileList.FavoriteItems.sfl4", 100)  # not ours
        t = self.keys(include_browsers=False)["recent_items"]
        self.assertEqual([p.name for p in t.paths], ["com.apple.LSSharedFileList.RecentDocuments.sfl4"])

    def test_blocked_folder_is_shown_not_hidden(self):
        folder = self.home / LSFL
        folder.mkdir(parents=True)
        touch(self.home, f"{LSFL}/com.apple.LSSharedFileList.RecentDocuments.sfl4")
        os.chmod(folder, 0)
        self.addCleanup(os.chmod, folder, stat.S_IRWXU)
        if os.access(folder, os.R_OK):
            self.skipTest("running as root: permissions not enforced")
        t = self.keys(include_browsers=False)["recent_items"]
        self.assertTrue(t.blocked)
        self.assertIn("Terminal", t.note)
        self.assertEqual(pv.build_privacy_plan(keys=["recent_items"], excludes=[]), [])

    def test_no_quick_look_row(self):
        touch(self.home, "Library/Caches/com.apple.QuickLook.thumbnailcache/index.sqlite")
        self.assertNotIn("quicklook", self.keys(include_browsers=False))

    def test_safari_cookies_in_the_container(self):
        c = touch(self.home, "Library/Containers/com.apple.Safari/Data/Library/Cookies/Cookies.binarycookies")
        touch(self.home, "Library/Safari/History.db")
        t = self.keys(running=[])["safari"]
        self.assertIn(c, t.paths)

    def test_chromium_old_and_new_cookie_locations(self):
        old = touch(self.home, f"{BRAVE}/Cookies")
        new = touch(self.home, f"{BRAVE}/Network/Cookies")
        hist = touch(self.home, f"{BRAVE}/History")
        self.assertEqual(self.keys(running=[])["brave"].paths, [old, new, hist])

    def test_open_browser_is_skipped(self):
        touch(self.home, f"{BRAVE}/Cookies")
        touch(self.home, "Library/Safari/History.db")
        t = self.keys(running=["brave"])
        self.assertTrue(t["brave"].running)
        self.assertIn("close Brave Browser first", t["brave"].note)
        plan = pv.build_privacy_plan(include_browsers=True, excludes=[], running=["brave"])
        cats = {i.category for i in plan}
        self.assertNotIn("privacy_brave", cats)
        self.assertIn("privacy_safari", cats)

    def test_running_browsers_uses_exact_process_names(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0 if cmd[-1] == "Safari" else 1, "", "")
        self.assertEqual(pv.running_browsers(run), {"safari"})
        self.assertIn(["/usr/bin/pgrep", "-x", "Brave Browser"], calls)


if __name__ == "__main__":
    unittest.main()
