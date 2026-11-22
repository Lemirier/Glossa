from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop_tools import (
    choose_search_roots,
    find_files,
    extract_local_paths,
    is_search_directory_excluded,
    is_search_reparse_directory,
    list_directory_read_only,
    locate_and_read,
    read_given_local_paths,
    search_paths,
)


class DesktopSearchTests(unittest.TestCase):
    def test_search_skips_system_and_cache_trees_but_finds_user_file(self):
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            excluded_files = [
                root / "Users" / "person" / "AppData" / "Local" / "needle-cache.txt",
                root / "Users" / "person" / "project" / ".venv" / "needle-package.txt",
            ]
            for path in excluded_files:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("not user data", encoding="utf-8")

            wanted = root / "Users" / "person" / "Documents" / "needle-report.txt"
            wanted.parent.mkdir(parents=True, exist_ok=True)
            wanted.write_text("user data", encoding="utf-8")

            matches, _scanned, timed_out = search_paths("needle", [root / "Documents", root])

            self.assertFalse(timed_out)
            self.assertEqual(matches, [wanted])

    def test_explicit_scope_and_search_evidence_respect_directory_and_result_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            folder = parent / "project (training)"
            folder.mkdir()
            (parent / "outside-note.txt").touch()
            for n in range(12):
                (folder / f"note-{n}.txt").touch()
            with patch("desktop_tools.existing_drive_roots", side_effect=AssertionError("scope widened")):
                self.assertEqual(choose_search_roots(str(folder)), [folder])
                for scope in (str(folder / "absent"), "unknown scope", str(parent / "outside-note.txt")):
                    self.assertEqual(find_files("note", scope)["error"], "no_roots")
                exact = find_files("note", str(folder))
                self.assertFalse(exact["truncated"])
                self.assertEqual(len(exact["matches"]), 12)
                self.assertTrue(all(path in exact["context"] for path in exact["matches"]))
                self.assertNotIn("outside-note", exact["context"])
                (folder / "note-extra.txt").touch()
                clipped = find_files("note", str(folder))
                self.assertEqual(len(clipped["matches"]), 12)
                self.assertTrue(clipped["truncated"])
                self.assertIn("不完整", clipped["context"])

    def test_incomplete_search_does_not_auto_open_the_only_visible_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            candidate = folder / "sub" / "note.txt"
            candidate.parent.mkdir()
            candidate.write_text("do not auto-open")
            with patch("desktop_tools.search_paths", return_value=([candidate], 123, True)):
                result = locate_and_read(str(folder / "note.txt"))
                self.assertTrue(result["truncated"])
                self.assertEqual(result["tool"], "file_search")
                self.assertNotIn("do not auto-open", str(result))
            with patch("desktop_tools.search_paths", return_value=([], 123, True)):
                missing = find_files("note", str(folder))
                self.assertTrue(missing["truncated"])
                self.assertIn("不完整", missing["context"])

    def test_root_system_name_is_not_blocked_inside_documents(self):
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            nested = root / "Documents" / "Windows" / "needle.txt"
            nested.parent.mkdir(parents=True, exist_ok=True)
            nested.write_text("ordinary user folder", encoding="utf-8")

            matches, _scanned, timed_out = search_paths("needle", [root / "Documents", root])

            self.assertFalse(timed_out)
            self.assertEqual(matches, [nested])

    def test_real_drive_root_system_directories_are_excluded(self):
        self.assertTrue(is_search_directory_excluded(Path("C:\\Windows")))
        self.assertTrue(is_search_directory_excluded(Path("C:\\Program Files")))
        self.assertTrue(is_search_directory_excluded(Path("C:\\$Recycle.Bin")))
        self.assertFalse(is_search_directory_excluded(Path("C:\\Users\\person\\Documents\\Windows")))

    def test_exclusion_predicate_covers_dependency_caches(self):
        self.assertTrue(is_search_directory_excluded(Path("project") / "node_modules"))
        self.assertTrue(is_search_directory_excluded(Path("project") / "__pycache__"))
        self.assertFalse(is_search_directory_excluded(Path("project") / "source"))

    def test_deadline_is_checked_during_one_large_directory_enumeration(self):
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            for index in range(128):
                (root / f"file-{index:03d}.txt").touch()

            with patch("desktop_tools.time.monotonic", side_effect=[0.0, 0.0, 21.0]):
                matches, scanned, timed_out = search_paths("needle", [root])

        self.assertEqual(matches, [])
        self.assertEqual(scanned, 128)
        self.assertTrue(timed_out)

    def test_windows_junction_is_treated_as_reparse_directory(self):
        entry = Mock()
        entry.is_symlink.return_value = False
        entry.is_junction.return_value = True

        self.assertTrue(is_search_reparse_directory(entry))


class LocalPathReadTests(unittest.TestCase):
    def test_extracts_concrete_paths_and_ignores_a_bare_drive(self):
        self.assertEqual(extract_local_paths(r"请读取 C:\notes.txt 并分析"), [r"C:\notes.txt"])
        self.assertEqual(extract_local_paths("看看 C:/Gloosa/README.md。"), ["C:/Gloosa/README.md"])
        self.assertEqual(
            extract_local_paths(r'打开 "D:\Program Files\my notes.txt"'),
            [r"D:\Program Files\my notes.txt"],
        )
        self.assertEqual(extract_local_paths(r"\\server\share\a.txt"), [r"\\server\share\a.txt"])
        self.assertEqual(extract_local_paths(r"C:\ 是盘符"), [])

    def test_exact_path_is_read_without_searching_for_another_file(self):
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            target = root / "hello.txt"
            target.write_text("你好标记", encoding="utf-8")
            (root / "docs").mkdir()
            (root / "docs" / "hello.txt").write_text("另一份", encoding="utf-8")

            result = locate_and_read(str(target))

        self.assertTrue(result["ok"])
        self.assertEqual(result["tool"], "file_read")
        self.assertIn("你好标记", result["context"])
        self.assertNotIn("另一份", result["context"])
        self.assertNotIn("located_from", result)

    def test_missing_path_opens_the_single_same_named_file_under_its_parent(self):
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            found = root / "docs" / "note.txt"
            found.parent.mkdir()
            found.write_text("唯一正文", encoding="utf-8")

            result = locate_and_read(str(root / "note.txt"))

        self.assertTrue(result["ok"])
        self.assertEqual(result["located_from"], str(root / "note.txt"))
        self.assertIn("唯一正文", result["context"])
        self.assertIn(str(found), result["context"])

    def test_several_same_named_files_are_listed_and_not_opened(self):
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            first = root / "a" / "same.txt"
            second = root / "b" / "same.txt"
            for path in (first, second):
                path.parent.mkdir()
                path.write_text(f"secret-{path.parent.name}", encoding="utf-8")

            result = locate_and_read(str(root / "same.txt"))

        self.assertTrue(result["ok"])
        self.assertEqual(result["tool"], "file_search")
        self.assertEqual(set(result["matches"]), {str(first), str(second)})
        self.assertNotIn("secret-a", result["context"])
        self.assertIn("没有擅自打开", result["reply"])

    def test_credential_file_is_not_read(self):
        with tempfile.TemporaryDirectory() as raw_root:
            secret = Path(raw_root) / ".env"
            secret.write_text("API_KEY=supersecret", encoding="utf-8")

            result = locate_and_read(str(secret))

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "sensitive_path")
        self.assertNotIn("supersecret", result["reply"])
        self.assertNotIn("supersecret", result.get("context") or "")

    def test_listing_shows_files_inside_immediate_subfolders_but_not_deeper(self):
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            (root / "README.md").write_text("顶层", encoding="utf-8")
            nested = root / "src" / "main.py"
            nested.parent.mkdir()
            nested.write_text("print(1)", encoding="utf-8")
            deep = root / "src" / "pkg" / "deep.py"
            deep.parent.mkdir()
            deep.write_text("print(2)", encoding="utf-8")
            secret = root / ".ssh" / "id_rsa"
            secret.parent.mkdir()
            secret.write_text("PRIVATE-KEY", encoding="utf-8")

            result = list_directory_read_only(root, True)

        self.assertIn("README.md", result["context"])
        self.assertIn("src/main.py", result["context"])
        self.assertIn("[DIR] src/pkg", result["context"])
        self.assertNotIn("deep.py", result["context"])
        self.assertNotIn("id_rsa", result["context"])
        self.assertNotIn("PRIVATE-KEY", result["context"])
        self.assertIn("[DIR] .ssh", result["context"])

    def test_several_given_paths_are_read_together(self):
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            first = root / "a.txt"
            second = root / "b.txt"
            first.write_text("甲文件", encoding="utf-8")
            second.write_text("乙文件", encoding="utf-8")

            result = read_given_local_paths([str(first), str(second)])

        self.assertTrue(result["ok"])
        self.assertIn("甲文件", result["context"])
        self.assertIn("乙文件", result["context"])


if __name__ == "__main__":
    unittest.main()
