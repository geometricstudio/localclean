"""How localclean starts its own commands (localclean.launch)."""

import importlib.metadata
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from localclean import __version__
from localclean.launch import cli_command

ROOT = Path(__file__).resolve().parent.parent


def _installed() -> bool:
    try:
        importlib.metadata.distribution("localclean")
        return True
    except importlib.metadata.PackageNotFoundError:
        return False


class LaunchTests(unittest.TestCase):
    def test_command_shape(self):
        self.assertEqual(cli_command("/venv/bin/python"), ["/venv/bin/python", "-P", "-m", "localclean"])

    def test_nothing_uses_the_old_root_launcher(self):
        """localclean.py was retired; every launcher goes through `-P -m localclean`."""
        files = [*ROOT.joinpath("localclean").rglob("*.py"), *ROOT.joinpath("bin").iterdir()]
        offenders = [
            str(f.relative_to(ROOT)) for f in files
            if f.is_file() and f.suffix in {".py", ""} and re.search(r"\blocalclean\.py\b", f.read_text(errors="ignore"))
        ]
        self.assertEqual(offenders, [])

    @unittest.skipUnless(sys.version_info >= (3, 11), "-P needs Python 3.11+")
    @unittest.skipUnless(_installed(), "needs localclean installed (pip install -e .)")
    def test_starts_from_a_folder_with_a_localclean_folder_in_it(self):
        """Your home folder holds ~/localclean (the reports). It must not hide the real package."""
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / "localclean" / "reports").mkdir(parents=True)
            r = subprocess.run(cli_command(sys.executable) + ["--version"],
                               cwd=home, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(__version__, r.stdout)


if __name__ == "__main__":
    unittest.main()
