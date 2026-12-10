"""Menu-bar issues from health results, without rumps or a live Mac."""

import unittest

from localclean.menubar_actions import issue_terminal_actions
from localclean.menubar_status import (
    AREA_ACTIONS,
    CACHE_MIN_BYTES,
    DASHBOARD_TABS,
    big_caches,
    human,
    indicator,
    issues_from_status,
    network_row,
    notes_from_status,
)


def _status(*rows):
    return {"score": 65, "label": "Okay", "rows": [
        {"area": a, "status": s, "details": d, "action": act} for a, s, d, act in rows]}


class IssuesTests(unittest.TestCase):
    def test_security_row_becomes_red_issue_opening_updates_tab(self):
        issues = issues_from_status(_status(
            ("Storage", "ok", "40% free", "Healthy"),
            ("Security updates", "bad", "1 app changed after signing", "Open Updates"),
        ))
        self.assertEqual([i.area for i in issues], ["Security updates"])
        self.assertEqual(issues[0].status, "bad")
        self.assertEqual(issues[0].action, "tab:updates")

    def test_storage_issue_only_when_storage_row_says_so(self):
        # A red security row must not raise a storage issue (the old regex did).
        issues = issues_from_status(_status(
            ("Storage", "ok", "40% free", "Healthy"),
            ("Security updates", "bad", "act now", ""),
        ))
        self.assertNotIn("Storage", [i.area for i in issues])

    def test_ok_and_unknown_rows_are_skipped_and_red_sorts_first(self):
        issues = issues_from_status(_status(
            ("Uptime", "ok", "2 days", "Good"),
            ("Load", "unknown", "Unknown", ""),
            ("Memory", "warn", "HIGH · swap 3 GB", "localclean memory"),
            ("Storage", "bad", "12% free", "Urgent cleanup"),
        ))
        self.assertEqual([i.area for i in issues], ["Storage", "Memory"])

    def test_menu_text_is_short_and_detail_keeps_the_advice(self):
        long = "HIGH · swap 9.9 GB · compressor 8.1 GB · Apple free 4% · and more words here"
        (issue,) = issues_from_status(_status(("Memory", "warn", long, "localclean memory")))
        self.assertLessEqual(len(issue.text), 60)
        self.assertIn("localclean memory", issue.detail)

    def test_every_mapped_action_points_somewhere_real(self):
        for area, action in AREA_ACTIONS.items():
            kind, _, target = action.partition(":")
            if kind == "tab":
                self.assertIn(target, DASHBOARD_TABS, area)
            elif action:
                self.assertEqual(kind, "term", area)
                self.assertIn(target, issue_terminal_actions(), area)

    def test_terminal_issue_actions_are_read_only(self):
        for cmd in issue_terminal_actions().values():
            self.assertNotIn("--execute", cmd)
            self.assertNotIn("--relieve", cmd)


class NetworkRowTests(unittest.TestCase):
    def test_nothing_new_nothing_shown(self):
        self.assertIsNone(network_row(""))

    def test_new_destinations_are_amber_and_open_the_privacy_tab(self):
        st = {"rows": [network_row("2 new destinations (node)")]}
        (issue,) = issues_from_status(st)
        self.assertEqual(issue.text, "Network: 2 new destinations (node)")
        self.assertEqual(issue.action, "tab:privacy")
        self.assertEqual(indicator([issue], {}), "🟡")


class NotesTests(unittest.TestCase):
    def test_info_row_is_a_note_not_an_issue(self):
        st = _status(("Live Captions", "info", "on — Mac won't sleep while it runs", "Option-Command-F5"))
        self.assertEqual(issues_from_status(st), [])
        (note,) = notes_from_status(st)
        self.assertTrue(note.text.startswith("Live Captions on"))
        self.assertIn("Option-Command-F5", note.detail)
        self.assertEqual(indicator(issues_from_status(st), {}), "")


class CachesAndIndicatorTests(unittest.TestCase):
    def test_small_caches_are_not_offered(self):
        self.assertEqual(big_caches({"browser": 300 * 1024 ** 2, "adobe": 2 * CACHE_MIN_BYTES}),
                         {"adobe": 2 * CACHE_MIN_BYTES})
        self.assertEqual(big_caches(None), {})

    def test_indicator(self):
        red = issues_from_status(_status(("Storage", "bad", "10% free", "")))
        amber = issues_from_status(_status(("Uptime", "warn", "12 days", "")))
        self.assertEqual(indicator(red + amber, {}), "🔴")
        self.assertEqual(indicator(amber, {}), "🟡")
        self.assertEqual(indicator([], {"adobe": CACHE_MIN_BYTES}), "🟡")
        self.assertEqual(indicator([], {}), "")

    def test_human(self):
        self.assertEqual(human(int(2.5 * 1024 ** 3)), "2.5 GB")
        self.assertEqual(human(300 * 1024 ** 2), "300 MB")


if __name__ == "__main__":
    unittest.main()
