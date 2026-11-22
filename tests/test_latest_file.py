from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import desktop_tools
from designated_workspace import set_designated_workspace
from directory_files import directory_page
from workspace_tools import execute_workspace_tool


class LatestFileTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = base / "train"
        self.folder.mkdir()
        self.enterContext(patch("designated_workspace.store_path", return_value=base / "selection.json"))
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        self.epoch = 1_700_000_000_000_000_000

    def file(self, name, content, delta=0):
        path = self.folder / name
        path.write_text(content, encoding="utf-8")
        os.utime(path, ns=(self.epoch, self.epoch + delta))
        return path

    def list_both(self):
        return (
            desktop_tools.execute_model_tool("directory_list", {"path": str(self.folder)}),
            execute_workspace_tool("workspace_list", {"path": "."}),
        )

    def read_both(self):
        return (
            desktop_tools.execute_model_tool("file_read", {"path": str(self.folder), "latest_file": True}),
            execute_workspace_tool("workspace_read", {"path": ".", "latest_file": True}),
        )

    def test_rank_before_clipping_then_read_the_winner_even_with_the_same_display_second(self):
        for n in range(130):
            self.file(f"{n:03}.txt", "old")
        runner_up = self.file("样例甲.py", "runner up", 100)
        winner = self.file("样例乙.py", "correct file", 400)
        self.assertGreater(winner.stat().st_mtime_ns, runner_up.stat().st_mtime_ns)
        nested = self.folder / "new directory"
        nested.mkdir()
        (nested / "child.py").write_text("outside this level", encoding="utf-8")

        for listing in self.list_both():
            evidence = listing.get("context") or listing["reply"]
            self.assertTrue(listing["truncated"])
            self.assertIn(f"本层最近修改的文件：{winner}", evidence)
            self.assertLess(evidence.index(winner.name), evidence.index(runner_up.name))
        for result in self.read_both():
            self.assertTrue(result["ok"], result)
            self.assertEqual(Path(result["path"]), winner)
            self.assertEqual(result["modified_ns"], winner.stat().st_mtime_ns)
            self.assertIn("correct file", result["context"])
            self.assertNotIn("runner up", result["context"])

    def test_pattern_is_applied_before_ranking_and_clipping(self):
        winner = self.file("lesson.PY", "wanted", 100)
        self.file("old.py", "old")
        for index in range(132):
            self.file(f"notes-{index:03}.txt", "unrelated", 1000 + index)
        for name in ("file_read", "workspace_read", "directory_list", "workspace_list"):
            with self.subTest(tool=name):
                args = {"path": str(self.folder), "file_pattern": "*.py", "latest_file": True}
                result = desktop_tools.execute_model_tool(name, args)
                self.assertTrue(result["ok"], result)
                self.assertIn(str(winner), result.get("context") or result["reply"])
                self.assertNotIn("notes-", str(result))
                if name.endswith("read"):
                    self.assertEqual(Path(result["path"]), winner)
                else:
                    self.assertFalse(result["truncated"])
                args["file_pattern"] = "*.rs"
                empty = desktop_tools.execute_model_tool(name, args)
                self.assertNotIn("notes-", str(empty))
                if name.endswith("read"):
                    self.assertEqual(empty["error"], "no_files")

    def test_equal_modification_times_break_ties_by_filename_and_recheck_each_call(self):
        z = self.file("z.py", "z")
        a = self.file("a.py", "a")
        for result in self.read_both():
            self.assertEqual(Path(result["path"]), a)
        os.utime(z, ns=(self.epoch, self.epoch + 1_000_000_000))
        for result in self.read_both():
            self.assertEqual(Path(result["path"]), z)

    def test_sensitive_winner_is_not_read_or_replaced_by_the_runner_up(self):
        self.file("8.py", "older content")
        self.file(".env", "secret content", 1000)
        for result in self.read_both():
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "sensitive_path")
            self.assertNotIn("secret content", str(result))
            self.assertNotIn("older content", str(result))

    def test_empty_directory_and_incomplete_scan_do_not_report_a_winner(self):
        (self.folder / "sub").mkdir()
        for result in self.read_both():
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "no_files")
        self.file("a.txt", "a")
        self.file("b.txt", "b")
        page = directory_page(self.folder, 1, scan_limit=1)
        self.assertFalse(page.complete)
        self.assertIsNone(page.latest())
        with patch("directory_files.time.monotonic", side_effect=[0, 21, 0, 21]):
            for result in self.read_both():
                self.assertEqual(result["error"], "incomplete_directory_scan")


if __name__ == "__main__":
    unittest.main()
