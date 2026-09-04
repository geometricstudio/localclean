"""
Tests for global_excludes / per-category exclude glob support.

Regression coverage for a real gap found during a code review: the
`excludes` parameter was threaded through every scan_* function's
signature (and documented in README.md / config.example.toml as a real
safety control) but no function body ever actually applied it, and the
`clean` command didn't even pass excludes into scan_category at all.
These tests exercise the fix end to end so this can't silently regress.
"""

import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from localclean.categories.definitions import Category, RiskLevel
from localclean.core.scanner import (
    _matches_exclude,
    scan_dev_artifacts,
    scan_old_downloads,
    scan_simple_directory,
    walk_old_files,
)


class MatchesExcludeTests(unittest.TestCase):
    def test_leading_and_trailing_glob_matches_contents(self):
        p = Path("/Users/me/Projects/repo/.venv/lib/site-packages/foo.py")
        self.assertTrue(_matches_exclude(p, ["**/.venv/**"]))

    def test_trailing_glob_also_matches_the_directory_itself(self):
        # A bare fnmatch of "**/.venv/**" against ".../repo/.venv" (no trailing
        # segment) would NOT match — this is the case that needs the "core"
        # fallback so directory-level excludes work, not just their contents.
        p = Path("/Users/me/Projects/repo/.venv")
        self.assertTrue(_matches_exclude(p, ["**/.venv/**"]))

    def test_no_false_positive(self):
        p = Path("/Users/me/Projects/repo/src/main.py")
        self.assertFalse(_matches_exclude(p, ["**/.venv/**", "**/node_modules/**"]))

    def test_bare_filename_pattern(self):
        p = Path("/Users/me/Desktop/.DS_Store")
        self.assertTrue(_matches_exclude(p, ["**/.DS_Store"]))

    def test_empty_patterns_never_match(self):
        p = Path("/Users/me/Desktop/.DS_Store")
        self.assertFalse(_matches_exclude(p, []))
        self.assertFalse(_matches_exclude(p, None))


class WalkOldFilesExcludeTests(unittest.TestCase):
    def test_excludes_matching_subtree(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "SomeApp"
            sub = app / "cache"
            sub.mkdir(parents=True)
            keep = app / "old.log"
            skip = sub / "old_cache.log"
            keep.write_text("x")
            skip.write_text("x")
            old_time = time.time() - 10 * 86400
            os.utime(keep, (old_time, old_time))
            os.utime(skip, (old_time, old_time))

            found = walk_old_files(root, min_age_days=7, excludes=["**/cache/**"])
            names = {item.path.name for item in found}
            self.assertIn("old.log", names)
            self.assertNotIn("old_cache.log", names)


class ScanSimpleDirectoryExcludeTests(unittest.TestCase):
    def test_skips_excluded_target_path(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "Caches"
            target.mkdir()
            (target / "pad.bin").write_bytes(b"0" * (1024 * 1024))

            cat = Category(
                key="user_caches", name="x", description="x", risk=RiskLevel.LOW,
                target_paths=[str(target)],
            )
            result = scan_simple_directory(cat, excludes=[str(target)])
            self.assertEqual(result.total_size_bytes, 0)
            self.assertEqual(len(result.items), 0)
            self.assertEqual(result.skipped_by_exclude, 1)


class ScanSimpleDirectorySymlinkExcludeTests(unittest.TestCase):
    def test_matches_exclude_written_against_the_unresolved_path(self):
        # Regression test for a real failure found by running the suite on
        # actual macOS: .resolve() rewrites /tmp -> /private/tmp and
        # /var -> /private/var, so a path the scanner actually checks can
        # differ from the same path exactly as a user wrote it in an exclude
        # pattern. Reproduced here with our own symlink so it's deterministic
        # on any OS, not dependent on macOS's specific /tmp layout.
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            real_root = Path(tmp) / "real"
            real_root.mkdir()
            alias_root = Path(tmp) / "alias"
            alias_root.symlink_to(real_root, target_is_directory=True)

            # As a user would configure/paste it: the alias (unresolved) path.
            target = alias_root / "Caches"
            (real_root / "Caches").mkdir()
            (real_root / "Caches" / "pad.bin").write_bytes(b"0" * (1024 * 1024))

            cat = Category(
                key="user_caches", name="x", description="x", risk=RiskLevel.LOW,
                target_paths=[str(target)],
            )
            result = scan_simple_directory(cat, excludes=[str(target)])
            self.assertEqual(result.total_size_bytes, 0)
            self.assertEqual(len(result.items), 0)


class ScanOldDownloadsExcludeTests(unittest.TestCase):
    def test_skips_excluded_entry(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            downloads = home / "Downloads"
            downloads.mkdir()
            keep = downloads / "keep.zip"
            skip = downloads / "SECRET_BACKUP.zip"
            for f in (keep, skip):
                f.write_bytes(b"0" * (60 * 1024 * 1024))
                old_time = time.time() - 90 * 86400
                os.utime(f, (old_time, old_time))

            cat = Category(key="old_downloads", name="x", description="x", risk=RiskLevel.LOW)
            with patch("pathlib.Path.home", return_value=home):
                result = scan_old_downloads(cat, excludes=["**/SECRET_BACKUP.zip"])

            names = {item.path.name for item in result.items}
            self.assertIn("keep.zip", names)
            self.assertNotIn("SECRET_BACKUP.zip", names)


class ScanDevArtifactsExcludeTests(unittest.TestCase):
    def test_skips_excluded_project(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            keep_nm = home / "Projects" / "app-a" / "node_modules"
            skip_nm = home / "Projects" / "app-b" / "node_modules"
            keep_nm.mkdir(parents=True)
            skip_nm.mkdir(parents=True)
            (keep_nm / "pad.bin").write_bytes(b"0" * (12 * 1024 * 1024))
            (skip_nm / "pad.bin").write_bytes(b"0" * (12 * 1024 * 1024))

            cat = Category(key="dev_artifacts", name="x", description="x", risk=RiskLevel.DEVELOPER)
            with patch("pathlib.Path.home", return_value=home):
                result = scan_dev_artifacts(cat, excludes=["**/app-b/**"])

            paths = [str(item.path) for item in result.items]
            self.assertTrue(any("app-a" in p for p in paths))
            self.assertFalse(any("app-b" in p for p in paths))


if __name__ == "__main__":
    unittest.main()
