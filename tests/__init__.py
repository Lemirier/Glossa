"""Package-mode test bootstrap.

``unittest discover -s tests -t .`` imports this package before importing any
test module. The legacy ``discover -s tests`` mode bypasses ``__init__`` and is
covered independently by ``test_000_bootstrap.py``.
"""

from __future__ import annotations

from ._bootstrap import ensure_test_environment


TEST_DATA_DIR = ensure_test_environment()
