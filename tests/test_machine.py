"""Unit tests for truthful memory/load parsing (no live Mac required)."""

import unittest
from unittest.mock import patch

from localclean.core.machine import (
    _parse_bytes_from_sysctl_swap,
    macos_major,
    macos_marketing_name,
    read_load,
)
from localclean.maintenance.btm import parse_dumpbtm


class MachineTests(unittest.TestCase):
    def test_swap_parse(self):
        used, total = _parse_bytes_from_sysctl_swap(
            "vm.swapusage: total = 3072.00M  used = 1964.38M  free = 1107.62M  (encrypted)"
        )
        self.assertEqual(total, int(3072.00 * 1024 * 1024))
        self.assertEqual(used, int(1964.38 * 1024 * 1024))

    def test_tahoe_name(self):
        self.assertEqual(macos_marketing_name("26.6.2"), "Tahoe")
        self.assertEqual(macos_marketing_name("15.4"), "Sequoia")

    def test_macos_27_has_no_marketing_name_yet(self):
        self.assertEqual(macos_marketing_name("27.0.1"), "")

    def test_macos_major(self):
        self.assertEqual(macos_major("27.0.1"), 27)
        self.assertEqual(macos_major("15.4"), 15)
        self.assertEqual(macos_major(""), 0)
        self.assertEqual(macos_major("garbage"), 0)

    def test_dumpbtm_skips_developer_parents(self):
        sample = """
 #1:
                 Name: Adobe Creative Cloud
                 Type: developer (0x20)
          Disposition: [disabled, allowed, not notified] (0x2)
           Identifier: Adobe Creative Cloud
 #2:
                 Name: AGSService
       Developer Name: Adobe Creative Cloud
                 Type: legacy daemon (0x10010)
          Disposition: [enabled, allowed, notified] (0xb)
           Identifier: 16.Adobe_Genuine_Software_Integrity_Service
 #3:
                 Name: com.macpaw.CleanMyMac5.Agent
                 Type: legacy daemon (0x10010)
          Disposition: [enabled, allowed, notified] (0xb)
"""
        items = parse_dumpbtm(sample)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].name, "AGSService")
        self.assertTrue(items[0].enabled)
        self.assertEqual(items[1].name, "com.macpaw.CleanMyMac5.Agent")

    def test_load_ratio_uses_core_count(self):
        import localclean.core.machine as m

        with patch.object(
            m, "_sysctl",
            lambda name: "{ 2.51 2.19 2.18 }" if name == "vm.loadavg" else "",
        ):
            snap = read_load(ncpu=10)
            self.assertEqual(snap.pressure, "NORMAL")
            snap2 = read_load(ncpu=2)
            self.assertIn(snap2.pressure, ("HIGH", "CRITICAL"))


class AgedLogWalkTests(unittest.TestCase):
    def test_walk_uses_file_mtime_not_directory(self):
        import os
        import tempfile
        import time
        from pathlib import Path
        from localclean.core.scanner import walk_old_files

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "SomeApp"
            app.mkdir()
            old = app / "old.log"
            new = app / "new.log"
            old.write_text("old")
            new.write_text("new")
            old_time = time.time() - 10 * 86400
            os.utime(old, (old_time, old_time))
            # Directory is "recent" (just created). Old file must still be found.
            found = walk_old_files(root, min_age_days=7)
            paths = {p.path.name for p in found}
            self.assertIn("old.log", paths)
            self.assertNotIn("new.log", paths)


if __name__ == "__main__":
    unittest.main()
