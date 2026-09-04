"""
CLI `scan` and dashboard SmartScan must not advertise two different
numbers under almost the same Downloads label.

Regression: smartscan._scan_downloads() used to `du` the entire
~/Downloads folder, while scanner.scan_old_downloads() only counts
entries over 50 MB (and skips files that are both newer than 60 days
and under 50 MB). A 1.6 GB vs 1.9 GB mismatch on the same machine
was that gap, not a rounding error.
"""

import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from localclean.categories.definitions import get_category
from localclean.core.scanner import run_du_size, scan_old_downloads
from localclean.smartscan import _scan_downloads


class SmartscanDownloadsMatchesCliTests(unittest.TestCase):
    def test_downloads_finding_uses_scan_old_downloads_not_raw_du(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            downloads = home / "Downloads"
            downloads.mkdir()

            # Counted by Old Downloads: old and over 50 MB.
            reclaimable = downloads / "old_installer.dmg"
            reclaimable.write_bytes(b"0" * (60 * 1024 * 1024))
            old = time.time() - 90 * 86400
            os.utime(reclaimable, (old, old))

            # In the folder, but NOT Old Downloads: old and under 50 MB.
            noise = downloads / "notes.pdf"
            noise.write_bytes(b"0" * (40 * 1024 * 1024))
            os.utime(noise, (old, old))

            cat = get_category("old_downloads")
            missing_cfg = home / "no-such-config.toml"
            with patch("localclean.core.config.DEFAULT_CONFIG_PATH", missing_cfg):
                with patch("pathlib.Path.home", return_value=home):
                    cli = scan_old_downloads(cat, excludes=[])
                    findings = _scan_downloads()
                    raw_folder = run_du_size(downloads) or 0

            self.assertEqual(len(cli.items), 1)
            self.assertEqual(cli.items[0].path.name, "old_installer.dmg")
            self.assertGreater(raw_folder, cli.total_size_bytes)

            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].title, "Old Downloads")
            self.assertEqual(findings[0].size_bytes, cli.total_size_bytes)
            self.assertNotEqual(findings[0].size_bytes, raw_folder)
            self.assertIn("old_downloads", findings[0].command)


class SmartscanHonorsConfigExcludesTests(unittest.TestCase):
    def test_downloads_tile_shrinks_when_config_excludes_a_file(self):
        """Temp config.toml + temp home: dashboard Old Downloads must
        drop a file listed in [global_excludes], same as CLI scan."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            downloads = home / "Downloads"
            downloads.mkdir()
            keep = downloads / "keep.zip"
            skip = downloads / "SECRET_BACKUP.zip"
            old = time.time() - 90 * 86400
            for f in (keep, skip):
                f.write_bytes(b"0" * (60 * 1024 * 1024))
                os.utime(f, (old, old))

            cfg_path = home / "config.toml"
            cfg_path.write_text(
                "[global_excludes]\n"
                'patterns = ["**/SECRET_BACKUP.zip"]\n',
                encoding="utf-8",
            )

            cat = get_category("old_downloads")
            with patch("localclean.core.config.DEFAULT_CONFIG_PATH", cfg_path):
                from localclean.core.config import resolve_config
                cfg = resolve_config(None)
                self.assertTrue(cfg.loaded)
                self.assertIn("**/SECRET_BACKUP.zip", cfg.global_excludes)

                with patch("pathlib.Path.home", return_value=home):
                    with_exclude = scan_old_downloads(
                        cat, excludes=cfg.global_excludes
                    )
                    without = scan_old_downloads(cat, excludes=[])
                    findings = _scan_downloads()

            self.assertEqual(len(without.items), 2)
            self.assertEqual(len(with_exclude.items), 1)
            self.assertEqual(with_exclude.items[0].path.name, "keep.zip")
            self.assertLess(with_exclude.total_size_bytes, without.total_size_bytes)

            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].title, "Old Downloads")
            self.assertEqual(findings[0].size_bytes, with_exclude.total_size_bytes)
            self.assertNotEqual(findings[0].size_bytes, without.total_size_bytes)


if __name__ == "__main__":
    unittest.main()
