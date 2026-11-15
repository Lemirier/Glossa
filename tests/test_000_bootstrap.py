"""Alphabetically first safety net for top-level unittest discovery.

``python -m unittest discover -s tests`` imports test files as top-level
modules and therefore never executes ``tests/__init__.py``. Importing this file
first establishes the same isolation before later tests import Glossa.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

try:  # Package-style discovery: tests.test_000_bootstrap
    from ._bootstrap import ensure_test_environment
except ImportError:  # Legacy discovery: test_000_bootstrap
    from _bootstrap import ensure_test_environment


TEST_DATA_DIR = ensure_test_environment()
PROJECT_DATA_DIR = Path(__file__).resolve().parents[1] / "data"


class TestEnvironmentBootstrapTests(unittest.TestCase):
    def test_bootstrap_is_idempotent_private_and_offscreen(self):
        self.assertEqual(ensure_test_environment(), TEST_DATA_DIR)
        self.assertTrue(TEST_DATA_DIR.is_dir())
        self.assertNotEqual(TEST_DATA_DIR.resolve(), PROJECT_DATA_DIR.resolve())
        self.assertEqual(Path(os.environ["GLOSSA_DATA_DIR"]).resolve(), TEST_DATA_DIR)
        self.assertEqual(os.environ.get("QT_QPA_PLATFORM"), "offscreen")

    def test_import_time_application_paths_are_inside_test_directory(self):
        # Imports stay inside the test method so this bootstrap always runs
        # first, even when this file itself is executed directly.
        import api_auth
        import app_logging
        import main
        from turn_store import TurnStore

        self.assertEqual(main.memory_store.data_dir.resolve(), TEST_DATA_DIR)
        self.assertEqual(TurnStore().data_dir.resolve(), TEST_DATA_DIR)
        self.assertEqual(app_logging.LOG_PATH.resolve().parent, TEST_DATA_DIR)
        self.assertEqual(api_auth.TOKEN_PATH.resolve().parent.parent, TEST_DATA_DIR)


if __name__ == "__main__":
    unittest.main()
