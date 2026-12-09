"""Cleanups record where each item landed in the Trash, so `undo` needn't guess.

send2trash is replaced by a stand-in that moves items into a temporary
"Trash" the way macOS does (renaming clashes), so nothing real is touched.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localclean.core import executor


class _FakeTrash(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.trash = self.root / "Trash"
        self.trash.mkdir()
        self.reports = self.root / "reports"
        self.reports.mkdir()
        patches = [
            patch.object(executor, "TRASH_DIR", self.trash),
            patch.object(executor, "send2trash", self.fake_send2trash),
            patch.object(executor, "_get_report_dir", lambda: self.reports),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def fake_send2trash(self, path):
        src = Path(path)
        dest, n = self.trash / src.name, 2
        while dest.exists():
            dest = self.trash / f"{src.name} {n}"
            n += 1
        src.rename(dest)

    def make(self, rel):
        p = self.root / rel
        p.mkdir(parents=True)
        return p


class LocateTests(_FakeTrash):
    def test_returns_where_the_item_landed(self):
        p = self.make("Logs/LM Studio")
        self.assertEqual(executor.trash_and_locate(p), self.trash / "LM Studio")

    def test_follows_the_trash_renaming_a_clash(self):
        (self.trash / "LM Studio").mkdir()
        p = self.make("Logs/LM Studio")
        self.assertEqual(executor.trash_and_locate(p), self.trash / "LM Studio 2")

    def test_unsure_when_nothing_new_appears(self):
        """e.g. the item went to another volume's Trash."""
        p = self.make("Logs/LM Studio")
        with patch.object(executor, "send2trash", lambda path: None):
            self.assertIsNone(executor.trash_and_locate(p))

    def test_unsure_when_two_things_appear_at_once(self):
        p = self.make("Logs/LM Studio")

        def also_something_else(path):
            self.fake_send2trash(path)
            (self.trash / "Screenshot.png").write_text("x")

        with patch.object(executor, "send2trash", also_something_else):
            self.assertIsNone(executor.trash_and_locate(p))

    def test_unsure_when_the_trash_cannot_be_listed(self):
        p = self.make("Logs/LM Studio")
        with patch.object(executor, "_trash_entries", lambda: set()):
            self.assertIsNone(executor.trash_and_locate(p))


class ReportTests(_FakeTrash):
    def test_report_records_each_items_trash_location(self):
        a = self.make("Application Support/LM Studio")
        b = self.make("Logs/LM Studio")
        items = [
            executor.TrashItem(path=a, size_bytes=1, category="app"),
            executor.TrashItem(path=b, size_bytes=1, category="logs"),
        ]
        with patch.object(executor, "rprint"), patch.object(executor, "console"):
            result = executor.execute_trash_plan(items, dry_run=False, force=True, task_name="t")
        data = json.loads(result.report_path.with_suffix(".json").read_text())
        recorded = {i["path"]: i["trash_path"] for i in data["items"]}
        self.assertEqual(recorded[str(a)], str(self.trash / "LM Studio"))
        self.assertEqual(recorded[str(b)], str(self.trash / "LM Studio 2"))

    def test_dry_run_records_nothing_and_moves_nothing(self):
        a = self.make("Logs/LM Studio")
        item = executor.TrashItem(path=a, size_bytes=1, category="logs")
        with patch.object(executor, "rprint"), patch.object(executor, "console"), \
                patch.object(executor, "preview_plan"):
            executor.execute_trash_plan([item], dry_run=True)
        self.assertTrue(a.exists())
        self.assertIsNone(item.trash_path)


if __name__ == "__main__":
    unittest.main()
