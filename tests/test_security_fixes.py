"""Regression tests for the Dec 2026 bug and security pass."""

import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch


class LoginItemsTaskTests(unittest.TestCase):
    def test_login_items_task_runs_without_name_error(self):
        from localclean.maintenance.tasks import get_task
        with patch("localclean.maintenance.agents.get_agents_summary", return_value="a\nb"):
            self.assertEqual(get_task("login_items").run_func(dry_run=True), "a\nb")
            self.assertEqual(get_task("launch_agents").run_func(dry_run=True), "a\nb")


class AdminTrashQuotingTests(unittest.TestCase):
    def test_non_ascii_and_quotes_reach_applescript_unmangled(self):
        from localclean import protect
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        p = Path('/Library/LaunchAgents/Café "x".txt')
        with patch.object(protect, "_unload"), \
                patch.object(protect.subprocess, "run", side_effect=run):
            ok, _ = protect._admin_trash([p])
        self.assertTrue(ok)
        osa = seen[0][2]
        self.assertIn("Café", osa)
        self.assertNotIn("\\u00e9", osa)
        self.assertIn('\\"x\\"', osa)


class MaintenanceRunnerTests(unittest.TestCase):
    def test_commands_run_without_a_shell(self):
        from localclean.maintenance import runner
        from localclean.maintenance.tasks import get_task
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with patch.object(runner.subprocess, "run", side_effect=run):
            runner.run_task(get_task("quicklook"), execute=True, force=True)
        self.assertEqual(calls[0][0], ["qlmanage", "-r"])
        self.assertNotIn("shell", calls[0][1])


if __name__ == "__main__":
    unittest.main()
