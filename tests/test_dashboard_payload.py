"""The dashboard's data feed (`localclean smartscan --json`).

Every collector is replaced with a stand-in, so this checks the shape of
the feed and its failure handling without scanning the real Mac.
"""

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from localclean import smartscan as ss

KEYS = {"findings", "health", "lm_models", "agents", "apps", "large_files",
        "history", "privacy", "protect", "space_hidden"}


def _finding(title, priority=ss.Priority.P1):
    return ss.Finding(title=title, priority=priority, size_bytes=1024,
                      command="localclean clean", note="n", auto_executable=True)


class DashboardPayloadTests(unittest.TestCase):
    def setUp(self):
        stubs = {
            "run_smartscan": lambda quiet=False: [_finding("Trash Bins"), _finding("LM Studio models")],
            "_dash_lm_models": lambda: [{"name": "m", "size": 1}],
            "_dash_health": lambda: {"score": 77},
            "_dash_agents": lambda: ["a"],
            "_dash_apps": lambda: ["app"],
            "_dash_history": lambda: [{"score": 70}],
            "_dash_privacy": lambda: ["p"],
            "_dash_protect": lambda: ["t"],
            "_dash_space_hidden": lambda: ["s"],
            "_dash_large_files": lambda: ["l"],
        }
        for name, fn in stubs.items():
            p = patch.object(ss, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def test_has_every_section_and_is_json(self):
        payload = ss.build_dashboard_payload()
        self.assertEqual(set(payload), KEYS)
        json.dumps(payload)  # must serialise
        self.assertEqual(payload["health"], {"score": 77})

    def test_finding_fields(self):
        [f] = ss.build_dashboard_payload()["findings"]
        self.assertEqual(f, {"title": "Trash Bins", "priority": 1, "size_bytes": 1024,
                             "command": "localclean clean", "note": "n", "auto_executable": True})

    def test_lm_studio_findings_are_left_to_their_own_section(self):
        titles = [f["title"] for f in ss.build_dashboard_payload()["findings"]]
        self.assertNotIn("LM Studio models", titles)

    def test_one_failing_section_leaves_the_rest(self):
        def boom():
            raise PermissionError("no Full Disk Access")
        with patch.object(ss, "_dash_apps", boom), patch.object(ss, "_dash_health", boom):
            payload = ss.build_dashboard_payload()
        self.assertEqual(payload["apps"], [])
        self.assertEqual(payload["health"], {"score": 0})
        self.assertEqual(payload["agents"], ["a"])

    def test_nothing_reaches_stdout_while_collecting(self):
        """The dashboard parses stdout as JSON, so a stray print would break it."""
        def noisy():
            print("Scanning…")
            return ["a"]
        out = io.StringIO()
        with patch.object(ss, "_dash_agents", noisy), redirect_stdout(out):
            ss.build_dashboard_payload()
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
