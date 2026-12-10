"""Local Time Machine snapshots (localclean.maintenance.snapshots).

`tmutil` is replaced with a stand-in, so nothing real is listed or deleted.
"""

import subprocess
import unittest

from localclean.maintenance import snapshots as snap

LISTING = """Snapshots for disk /:
com.apple.TimeMachine.2026-12-09-101112.local
com.apple.TimeMachine.2026-12-10-020304.local
"""


def fake_run(returncode=0, stdout="", stderr="", raises=None, calls=None):
    def run(cmd, **kwargs):
        if calls is not None:
            calls.append(cmd)
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
    return run


class ListTests(unittest.TestCase):
    def test_parses_names_and_dates_and_skips_the_header(self):
        got = snap.parse_snapshot_list(LISTING)
        self.assertEqual([s.date for s in got], ["2026-12-09-101112", "2026-12-10-020304"])
        self.assertEqual(got[0].name, "com.apple.TimeMachine.2026-12-09-101112.local")

    def test_none(self):
        self.assertEqual(snap.list_local_snapshots(fake_run(stdout="Snapshots for disk /:\n")), [])

    def test_tmutil_failure_is_an_error_not_an_empty_list(self):
        with self.assertRaises(snap.SnapshotListError) as cm:
            snap.list_local_snapshots(fake_run(returncode=1, stderr="Operation not permitted"))
        self.assertIn("Operation not permitted", str(cm.exception))

    def test_tmutil_missing_is_an_error(self):
        with self.assertRaises(snap.SnapshotListError):
            snap.list_local_snapshots(fake_run(raises=FileNotFoundError("tmutil")))


class DeleteTests(unittest.TestCase):
    def setUp(self):
        self.s = snap.parse_snapshot_list(LISTING)[0]

    def test_deletes_by_date_and_measures_freed_space(self):
        calls, free = [], iter([1_000, 6_000])
        res = snap.delete_snapshot(self.s, fake_run(calls=calls), lambda: next(free))
        self.assertTrue(res.ok)
        self.assertEqual(res.freed_bytes, 5_000)
        self.assertEqual(calls, [["tmutil", "deletelocalsnapshots", "2026-12-09-101112"]])

    def test_failure_is_reported_with_tmutils_message(self):
        free = iter([1_000, 1_000])
        res = snap.delete_snapshot(self.s, fake_run(returncode=1, stderr="needs sudo"), lambda: next(free))
        self.assertFalse(res.ok)
        self.assertEqual(res.error, "needs sudo")

    def test_never_raises(self):
        res = snap.delete_snapshot(self.s, fake_run(raises=subprocess.TimeoutExpired("tmutil", 60)),
                                   lambda: 0)
        self.assertFalse(res.ok)

    def test_free_space_going_down_counts_as_nothing_freed(self):
        free = iter([6_000, 1_000])  # something else filled the disk meanwhile
        res = snap.delete_snapshot(self.s, fake_run(), lambda: next(free))
        self.assertEqual(res.freed_bytes, 0)


if __name__ == "__main__":
    unittest.main()
