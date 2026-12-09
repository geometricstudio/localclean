"""Menu-bar Terminal commands, without rumps or a live Mac GUI.

Mirrors tests/test_command_excludes.py: assert the plan (here, the
command string) rather than launching the thing that consumes it.
"""

import unittest

from localclean.categories.definitions import CORE_CATEGORIES
from localclean.menubar_actions import (
    adobe_caches_command,
    browser_caches_command,
    memory_relief_command,
    wired_terminal_actions,
)


class BrowserCachesCommandTests(unittest.TestCase):
    def test_runs_clean_category_browser_caches_with_execute(self):
        self.assertIn("browser_caches", CORE_CATEGORIES)
        cmd = browser_caches_command()
        self.assertIn("clean --category browser_caches", cmd)
        self.assertIn("--execute", cmd)
        self.assertNotIn("#", cmd)
        self.assertNotIn("memory --relieve", cmd)

    def test_adobe_action_is_unchanged(self):
        self.assertEqual(
            adobe_caches_command(),
            "localclean maintain --tasks adobe --execute",
        )


class DeadMethodDecisionsTests(unittest.TestCase):
    def test_full_check_is_not_a_menu_action(self):
        """Full Diagnostics runs `localclean check`; there is no second check item."""
        actions = wired_terminal_actions()
        self.assertNotIn("full_check", actions)
        self.assertNotIn("check", actions)
        self.assertEqual(actions["diagnostics"], "localclean check")
        self.assertEqual(list(actions.values()).count("localclean check"), 1)

    def test_memory_relief_is_wired_as_execute(self):
        """Distinct from browser/Adobe tiles and from the full smoothness tune."""
        cmd = memory_relief_command()
        self.assertIn("memory --relieve", cmd)
        self.assertIn("--execute", cmd)
        self.assertEqual(
            wired_terminal_actions()["memory_relief"],
            cmd,
        )
        self.assertNotEqual(cmd, browser_caches_command())
        self.assertNotEqual(cmd, adobe_caches_command())


if __name__ == "__main__":
    unittest.main()
