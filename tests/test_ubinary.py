"""Tests for _thin_binary's codesign handling and the dumpbtm zero-items guard."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localclean.categories import universal_binaries as ub
from localclean.maintenance.btm import read_btm


def _fake_run(codesign_rc):
    def run(cmd, *args, **kwargs):
        cmd = [str(c) for c in cmd]
        if cmd[0] == "lipo" and "-remove" in cmd:
            Path(cmd[cmd.index("-output") + 1]).write_bytes(b"thin")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[0] == "lipo" and "-info" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "arm64", "")
        if cmd[0] == "codesign":
            return subprocess.CompletedProcess(cmd, codesign_rc, "", "bad signature" if codesign_rc else "")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    return run


class ThinBinaryTests(unittest.TestCase):
    def _binary(self, tmp):
        p = Path(tmp) / "lc_test_binary"
        p.write_bytes(b"original-fat-binary" * 10)
        return p

    def test_codesign_failure_restores_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._binary(tmp)
            original = p.read_bytes()
            with patch.object(ub.subprocess, "run", _fake_run(1)):
                ok, saved, err = ub._thin_binary(p)
            self.assertFalse(ok)
            self.assertEqual(saved, 0)
            self.assertIn("codesign failed", err)
            self.assertIn("original restored", err)
            self.assertEqual(p.read_bytes(), original)

    def test_codesign_success_keeps_thinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._binary(tmp)
            with patch.object(ub.subprocess, "run", _fake_run(0)):
                ok, saved, err = ub._thin_binary(p)
            self.assertTrue(ok)
            self.assertEqual(err, "")
            self.assertGreater(saved, 0)
            self.assertEqual(p.read_bytes(), b"thin")


class BtmGuardTests(unittest.TestCase):
    def _run(self, stdout):
        return subprocess.CompletedProcess(["sfltool", "dumpbtm"], 0, stdout, "")

    def test_unparseable_output_is_an_error(self):
        with patch("localclean.maintenance.btm.subprocess.run", return_value=self._run("totally new format\n")):
            report = read_btm()
        self.assertIn("parsed 0 items", report.error)
        self.assertFalse(report.raw_available)

    def test_empty_output_is_not_an_error(self):
        with patch("localclean.maintenance.btm.subprocess.run", return_value=self._run("")):
            report = read_btm()
        self.assertEqual(report.error, "")


if __name__ == "__main__":
    unittest.main()
