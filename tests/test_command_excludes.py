"""
global_excludes must apply to every command that can move real user files
to Trash, not only `scan` / `clean`.

These tests build a delete plan the same way the CLI does (via the plan
builders each command calls) and assert an excluded path never appears.
"""

import unittest
from pathlib import Path
from unittest.mock import patch

from localclean.categories.adobe import build_adobe_trash_plan
from localclean.categories.dev_tools import scan_dev_tools
from localclean.core.scanner import _matches_exclude
from localclean.uninstaller import AppInfo, build_uninstall_plan


class AdobePlanExcludeTests(unittest.TestCase):
    """`maintain --tasks adobe` and `smooth` both call build_adobe_trash_plan."""

    def test_excluded_cache_never_enters_the_plan(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / "Adobe_keep"
            skip = Path(tmp) / "Adobe_secret"
            keep.mkdir()
            skip.mkdir()
            (keep / "pad.bin").write_bytes(b"0" * 1024)
            (skip / "pad.bin").write_bytes(b"0" * 1024)

            with patch(
                "localclean.categories.adobe.expand_adobe_safe_locations",
                return_value=[keep, skip],
            ):
                plan = build_adobe_trash_plan(excludes=["**/Adobe_secret/**"])

            names = {item.path.name for item in plan}
            self.assertIn("Adobe_keep", names)
            self.assertNotIn("Adobe_secret", names)


class DevCleanExcludeTests(unittest.TestCase):
    """`devclean` scans then executes the returned targets."""

    def test_excluded_pip_cache_never_enters_the_plan(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            keep = home / "Library" / "Caches" / "pip"
            skip = home / ".cache" / "pip"
            keep.mkdir(parents=True)
            skip.mkdir(parents=True)
            (keep / "keep.bin").write_bytes(b"0" * 2048)
            (skip / "skip.bin").write_bytes(b"0" * 2048)

            with patch("localclean.categories.dev_tools.Path.home", return_value=home):
                result = scan_dev_tools(quiet=True, excludes=["**/.cache/pip/**"])

            trash_paths = [t.path for t in result.targets if t.path is not None]
            self.assertTrue(any(p == keep for p in trash_paths), trash_paths)
            self.assertFalse(any(p == skip for p in trash_paths), trash_paths)


class UninstallPlanExcludeTests(unittest.TestCase):
    """`uninstall` (and `maintain --tasks uninstall`) build a leftover plan."""

    def test_excluded_leftover_never_enters_the_plan(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            keep = home / "Library" / "Caches" / "com.example.keepapp"
            skip = home / "Library" / "Caches" / "com.example.skipapp"
            keep.mkdir(parents=True)
            skip.mkdir(parents=True)
            (keep / "a.bin").write_bytes(b"0" * 1024)
            (skip / "b.bin").write_bytes(b"0" * 1024)

            # Shared ident so *com.example* glob matches both leftover folders.
            info = AppInfo(
                name="example",
                path=None,
                bundle_id="com.example",
                executable="example",
            )

            with patch("localclean.uninstaller.Path.home", return_value=home):
                plan = build_uninstall_plan(
                    info, excludes=["**/com.example.skipapp/**"]
                )

            names = {item.path.name for item in plan}
            self.assertIn("com.example.keepapp", names)
            self.assertNotIn("com.example.skipapp", names)


class MatchesExcludeSanity(unittest.TestCase):
    def test_helper_still_sees_directory_and_contents(self):
        p = Path("/Users/me/.cache/pip")
        self.assertTrue(_matches_exclude(p, ["**/.cache/pip/**"]))


if __name__ == "__main__":
    unittest.main()
