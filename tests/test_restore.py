"""Safety rules for `localclean undo` (localclean.core.restore).

Everything runs in a temporary folder with a fake Trash and fake reports;
nothing in your real home folder or Trash is touched.
"""

import json
import tempfile
import unittest
from pathlib import Path

from localclean.core import restore as r


class _TempHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.trash = self.root / "Trash"
        self.trash.mkdir()
        self.reports = self.root / "reports"
        self.reports.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def trashed(self, name, text="data"):
        p = self.trash / name
        p.write_text(text)
        return p

    def report(self, name, executed=True, items_moved=1, items=None):
        p = self.reports / name
        p.write_text(json.dumps({
            "executed": executed,
            "task": "test",
            "timestamp": name,
            "summary": {"items_moved": items_moved, "total_size_human": "1 KB"},
            "items": items or [],
        }))
        return p


class PlanTests(_TempHome):
    def test_item_in_trash_is_found(self):
        t = self.trashed("notes.txt")
        [c] = r.plan_restore([{"path": str(self.root / "docs/notes.txt")}], self.trash)
        self.assertEqual(c.status, "found")
        self.assertEqual(c.trash_path, t)

    def test_existing_destination_is_never_planned(self):
        self.trashed("notes.txt")
        dest = self.root / "notes.txt"
        dest.write_text("newer version")
        [c] = r.plan_restore([{"path": str(dest)}], self.trash)
        self.assertEqual(c.status, "exists")
        self.assertIsNone(c.trash_path)

    def test_emptied_trash_is_missing(self):
        [c] = r.plan_restore([{"path": str(self.root / "gone.txt")}], self.trash)
        self.assertEqual(c.status, "missing")

    def test_numbered_copy_is_found(self):
        t = self.trashed("notes (2).txt")
        self.assertEqual(r.trash_matches(self.root / "notes.txt", self.trash), [t])

    def test_lookalike_names_are_not_matched(self):
        self.trashed("notes-old.txt")
        self.trashed("notes2.txt")
        self.trashed("notes.md")
        self.assertEqual(r.trash_matches(self.root / "notes.txt", self.trash), [])

    def test_planning_changes_nothing(self):
        t = self.trashed("notes.txt")
        r.plan_restore([{"path": str(self.root / "notes.txt")}], self.trash)
        self.assertTrue(t.exists())
        self.assertFalse((self.root / "notes.txt").exists())


class SameNameTests(_TempHome):
    """Two different folders can both be called "LM Studio" in the Trash."""

    def setUp(self):
        super().setUp()
        self.app_support = self.root / "Application Support/LM Studio"
        self.logs = self.root / "Logs/LM Studio"
        (self.trash / "LM Studio").mkdir()
        (self.trash / "LM Studio 2").mkdir()

    def test_old_report_with_shared_names_is_ambiguous_not_guessed(self):
        """The real LM Studio report: both used to show Found, pointing at one item."""
        plan = r.plan_restore(
            [{"path": str(self.app_support)}, {"path": str(self.logs)}], self.trash
        )
        self.assertEqual([c.status for c in plan], ["ambiguous", "ambiguous"])
        self.assertTrue(all(c.trash_path is None for c in plan))

    def test_recorded_locations_restore_each_item_to_its_own_place(self):
        plan = r.plan_restore([
            {"path": str(self.app_support), "trash_path": str(self.trash / "LM Studio 2")},
            {"path": str(self.logs), "trash_path": str(self.trash / "LM Studio")},
        ], self.trash)
        self.assertEqual([c.status for c in plan], ["found", "found"])
        self.assertEqual(plan[0].trash_path, self.trash / "LM Studio 2")
        self.assertEqual(plan[1].trash_path, self.trash / "LM Studio")

    def test_recorded_location_emptied_from_trash_is_missing(self):
        [c] = r.plan_restore(
            [{"path": str(self.logs), "trash_path": str(self.trash / "LM Studio 9")}], self.trash
        )
        self.assertEqual(c.status, "missing")

    def test_recorded_location_outside_the_trash_is_not_trusted(self):
        elsewhere = self.root / "Documents/LM Studio"
        elsewhere.mkdir(parents=True)
        [c] = r.plan_restore(
            [{"path": str(self.logs), "trash_path": str(elsewhere)}], self.trash
        )
        self.assertNotEqual(c.trash_path, elsewhere)

    def test_unique_name_with_several_trash_matches_is_ambiguous(self):
        """An earlier cleanup left another "notes (1).txt" in the Trash."""
        self.trashed("notes.txt")
        self.trashed("notes (1).txt")
        [c] = r.plan_restore([{"path": str(self.root / "notes.txt")}], self.trash)
        self.assertEqual(c.status, "ambiguous")

    def test_name_match_never_takes_another_items_recorded_location(self):
        plan = r.plan_restore([
            {"path": str(self.app_support), "trash_path": str(self.trash / "LM Studio")},
            {"path": str(self.root / "Caches/LM Studio")},  # no record
        ], self.trash)
        self.assertEqual(plan[0].trash_path, self.trash / "LM Studio")
        self.assertNotEqual(plan[1].trash_path, self.trash / "LM Studio")

    def test_ambiguous_items_are_never_restored(self):
        [c, _] = r.plan_restore(
            [{"path": str(self.app_support)}, {"path": str(self.logs)}], self.trash
        )
        with self.assertRaises(ValueError):
            r.restore_one(c)
        self.assertFalse(self.app_support.exists())


class RestoreTests(_TempHome):
    def test_restores_and_recreates_missing_folders(self):
        self.trashed("notes.txt", "original")
        dest = self.root / "a/b/notes.txt"
        [c] = r.plan_restore([{"path": str(dest)}], self.trash)
        r.restore_one(c)
        self.assertEqual(dest.read_text(), "original")
        self.assertFalse((self.trash / "notes.txt").exists())

    def test_never_overwrites_a_file_created_after_planning(self):
        self.trashed("notes.txt", "old")
        dest = self.root / "notes.txt"
        [c] = r.plan_restore([{"path": str(dest)}], self.trash)
        dest.write_text("written while the plan was on screen")
        with self.assertRaises(FileExistsError):
            r.restore_one(c)
        self.assertEqual(dest.read_text(), "written while the plan was on screen")
        self.assertTrue((self.trash / "notes.txt").exists())

    def test_never_moves_a_folder_into_one_created_after_planning(self):
        (self.trash / "Cache").mkdir()
        dest = self.root / "Cache"
        [c] = r.plan_restore([{"path": str(dest)}], self.trash)
        dest.mkdir()
        with self.assertRaises(FileExistsError):
            r.restore_one(c)
        self.assertFalse((dest / "Cache").exists())

    def test_item_emptied_from_trash_after_planning(self):
        t = self.trashed("notes.txt")
        [c] = r.plan_restore([{"path": str(self.root / "notes.txt")}], self.trash)
        t.unlink()
        with self.assertRaises(FileNotFoundError):
            r.restore_one(c)

    def test_refuses_candidates_that_were_not_found(self):
        [c] = r.plan_restore([{"path": str(self.root / "gone.txt")}], self.trash)
        with self.assertRaises(ValueError):
            r.restore_one(c)


class ReportTests(_TempHome):
    def test_latest_skips_dry_runs_empty_and_broken_reports(self):
        good = self.report("2026-12-01.json")
        self.report("2026-12-02.json", executed=False)
        self.report("2026-12-03.json", items_moved=0)
        (self.reports / "2026-12-04.json").write_text("{not json")
        self.assertEqual(r.latest_undoable_report(self.reports), good)

    def test_no_undoable_report(self):
        self.report("2026-12-02.json", executed=False)
        self.assertIsNone(r.latest_undoable_report(self.reports))

    def test_report_by_name_or_full_path(self):
        p = self.report("2026-12-01.json")
        self.assertEqual(r.resolve_report("2026-12-01.json", self.reports), p)
        self.assertEqual(r.resolve_report(str(p), self.reports), p)
        with self.assertRaises(FileNotFoundError):
            r.resolve_report("nope.json", self.reports)

    def test_list_shows_only_executed_reports(self):
        self.report("2026-12-01.json")
        self.report("2026-12-02.json", executed=False)
        rows = r.list_reports(self.reports)
        self.assertEqual([p.name for _, p, _ in rows], ["2026-12-01.json"])
        self.assertEqual([n for n, _, _ in rows], [1])  # hidden dry runs don't use up numbers

    def test_reports_are_never_modified(self):
        p = self.report("2026-12-01.json")
        before = p.read_bytes()
        r.list_reports(self.reports)
        r.latest_undoable_report(self.reports)
        r.load_report(p)
        self.assertEqual(p.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
