from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import main
from api_auth import TOKEN_HEADER, TOKEN_PATH, api_headers, ensure_api_token
from desktop_tools import handle_desktop_tool


class ApiAuthTests(unittest.TestCase):
    def test_runtime_token_and_memory_directory_is_git_ignored(self):
        gitignore = (Path(main.__file__).resolve().parent / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("data/", gitignore.splitlines())

    def test_token_creation_is_stable_and_not_empty(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            token_path = Path(raw_dir) / "private" / "api_token"
            first = ensure_api_token(token_path)
            second = ensure_api_token(token_path)

            self.assertEqual(first, second)
            self.assertGreaterEqual(len(first), 32)
            self.assertEqual(token_path.read_text(encoding="utf-8").strip(), first)

    def test_all_http_routes_require_the_token(self):
        with TestClient(main.app) as client:
            unauthorized = client.get("/mode")
            wrong = client.get("/health", headers={TOKEN_HEADER: "x" * 43})
            authorized = client.get("/mode", headers=api_headers(main.API_TOKEN))

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(unauthorized.json()["error"], "unauthorized")
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(authorized.status_code, 200)
        self.assertEqual(authorized.headers["Cache-Control"], "no-store")
        self.assertNotIn(main.API_TOKEN, unauthorized.text + wrong.text + authorized.text)

    def test_unauthorized_reset_cannot_mutate_history(self):
        main.history.clear()
        main.history.append({"role": "user", "content": "keep me"})
        try:
            with TestClient(main.app) as client:
                response = client.post("/reset")
            self.assertEqual(response.status_code, 401)
            self.assertEqual(len(main.history), 1)
        finally:
            main.history.clear()

    def test_api_token_file_is_blocked_by_file_read_policy(self):
        result = handle_desktop_tool(f'/read "{TOKEN_PATH}"')

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "sensitive_path")
        self.assertTrue(result["sensitive_content_omitted"])


if __name__ == "__main__":
    unittest.main()
