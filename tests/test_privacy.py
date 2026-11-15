from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_tools import handle_desktop_tool, inspect_path_read_only
from memory_store import MemoryStore
from privacy import REDACTED_VALUE, redact_sensitive_text, sensitive_path_reason


class PrivacyTests(unittest.TestCase):
    def test_redaction_preserves_layout_and_handles_multiline_values(self):
        source = (
            "service:\n"
            "  host: localhost\n"
            "  password:\n"
            "    hunter2\n"
            "\n"
            "  api_key = \"sk-proj-abcdefghijklmnop\"\n"
            "  spinning: true\n"
        )

        safe, found = redact_sensitive_text(source)

        self.assertTrue(found)
        self.assertNotIn("hunter2", safe)
        self.assertNotIn("sk-proj-abcdefghijklmnop", safe)
        self.assertIn("  host: localhost\n", safe)
        self.assertIn("\n\n", safe)
        self.assertIn("  spinning: true\n", safe)
        self.assertIn(f"    {REDACTED_VALUE}\n", safe)

    def test_known_identity_card_token_and_private_key_are_redacted(self):
        source = (
            "身份证 11010519491231002X\n"
            "token ghp_abcdefghijklmnopqrstuvwxyz123456\n"
            "-----BEGIN PRIVATE KEY-----\n"
            "very-secret-material\n"
            "-----END PRIVATE KEY-----\n"
        )

        safe, found = redact_sensitive_text(source)

        self.assertTrue(found)
        self.assertNotIn("11010519491231002X", safe)
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz123456", safe)
        self.assertNotIn("very-secret-material", safe)

    def test_embedded_url_sensitive_query_values_are_redacted_in_plain_text(self):
        source = (
            "回调地址 https://example.test/callback?visible=yes&token=tiny-secret&session_id=s-2#done。\n"
            "签名链接 https://cdn.test/file?X-Amz-Signature=shortsig&download=1，继续。\n"
            "普通参数 https://example.test/?monkey=banana&key=short-key\n"
        )

        safe, found = redact_sensitive_text(source)

        self.assertTrue(found)
        for secret in ("tiny-secret", "s-2", "shortsig", "short-key"):
            self.assertNotIn(secret, safe)
        self.assertIn("visible=yes", safe)
        self.assertIn("download=1", safe)
        self.assertIn("monkey=banana", safe)
        self.assertGreaterEqual(safe.count(REDACTED_VALUE), 4)

    def test_links_model_names_identifiers_and_table_rules_survive(self):
        # Every line here was mangled into "[疑似密钥已省略]" in a real history
        # file before the long-run check learned what a key looks like.
        for line in (
            "我是 huihui_ai/Qwen3.8-abliterated:27b-q3_K。",
            "  pip install pygame -i https://pypi.tuna.tsinghua.edu.cn/simple",
            "|------|------|------------------------------|",
            "| [凤凰网](https://www.ifeng.com/c/8mXkAbCdEfG?showComments=0&isNews=1) |",
            "CODE_WORKSPACE_TARGET_PATTERN = re.compile(",
            "def test_explicit_lookup_searches_before_the_model_can_answer(self):",
            "XMLHttpRequestEventTarget.prototype.addEventListener",
            "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
            "unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF:Q4_K_M",
            "backend._lib.EVP_PKEY_CTX_set_rsa_oaep_md",
            "请求 f104fb06-c050-4632-ba47-b0f7f7c09251 已完成",
            "https://github.com/user/repo/commit/3f2a9c1e5b7d8f0a2c4e6b8d0f1a3c5e7b9d1f2a",
        ):
            with self.subTest(line=line):
                self.assertEqual(redact_sensitive_text(line), (line, False))

    def test_generated_keys_are_still_hidden(self):
        samples = {
            "urlsafe": "FPxBNZesb_85T9lnr_wpZvU6_dB7U8WwaOMsOqWynzg",
            "hex": "5efe28165fecdee768cbd1cec2be5450",
            "base64 with slashes": "SambQbX5neJQHz40/9tlUZIsv5Ak9dKBVnksYCHG",
        }
        for name, key in samples.items():
            with self.subTest(name=name):
                safe, found = redact_sensitive_text(f"新生成的是 {key} 别外传")
                self.assertTrue(found)
                for fragment in key.split("/"):
                    self.assertNotIn(fragment, safe)
                self.assertIn("[疑似密钥已省略]", safe)

    def test_a_key_inside_a_link_hides_only_the_key_segment(self):
        key = "p5JOZGAeunnTHFhOC7wHod_iXq"
        safe, found = redact_sensitive_text(f"webhook https://hooks.slack.com/services/T0AB12CD3/{key}")
        self.assertTrue(found)
        self.assertNotIn(key, safe)
        self.assertIn("https://hooks.slack.com/services/T0AB12CD3/[疑似密钥已省略]", safe)

    def test_sensitive_path_policy_blocks_credentials_but_not_normal_config(self):
        self.assertEqual(
            sensitive_path_reason(Path("C:\\Users\\person\\.ssh\\config")),
            "sensitive_directory",
        )
        self.assertEqual(sensitive_path_reason(Path("C:\\project\\.env.local")), "environment_file")
        self.assertEqual(
            sensitive_path_reason(Path("C:\\project\\config.local.json")),
            "local_secret_config",
        )
        self.assertIsNone(sensitive_path_reason(Path("C:\\project\\config\\settings.json")))

    def test_file_read_redacts_context_and_direct_reply_preview(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            path = Path(raw_dir) / "settings.txt"
            secret = "sk-proj-supersecretvalue12345"
            path.write_text(f"name = Glossa\napi_key = {secret}\n", encoding="utf-8")

            result = inspect_path_read_only(path, force_directory=False, pass_to_model=True)

        serialized = json.dumps(result, ensure_ascii=False)
        self.assertTrue(result["ok"])
        self.assertTrue(result["sensitive_content_omitted"])
        self.assertNotIn(secret, serialized)
        self.assertIn("name = Glossa", result["context"])

    def test_direct_read_command_rejects_environment_files_before_opening(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            path = Path(raw_dir) / ".env"
            secret = "DIRECT_COMMAND_SECRET"
            path.write_text(f"PASSWORD={secret}\n", encoding="utf-8")

            result = handle_desktop_tool(f'/read "{path}"')

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "sensitive_path")
        self.assertTrue(result["sensitive_content_omitted"])
        self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

    def test_resolved_symlink_alias_cannot_bypass_sensitive_directory(self):
        alias = Path("C:\\safe\\innocent.txt")
        resolved = Path("C:\\Users\\person\\.ssh\\config")

        with patch("privacy.Path.resolve", return_value=resolved):
            self.assertEqual(sensitive_path_reason(alias), "sensitive_directory")

    def test_memory_store_scrubs_history_pending_and_summary_on_disk(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            secret = "sk-proj-memorysecret123456"
            message = {"role": "assistant", "content": f"api_key={secret}"}

            store.save_history([message])
            store.append_pending([message])
            store.set_summary(f"记住 api_key={secret}", messages_added=1)

            disk_text = "\n".join(
                path.read_text(encoding="utf-8")
                for path in (store.history_path, store.pending_path, store.memory_path)
            )
            self.assertNotIn(secret, disk_text)
            self.assertNotIn(secret, store.get_summary())
            self.assertIn(REDACTED_VALUE, disk_text)

    def test_memory_store_scrubs_tokens_inside_embedded_urls(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            secret = "short-url-secret"
            message = {
                "role": "assistant",
                "content": f"请打开 https://example.test/callback?mode=ok&auth={secret}",
            }

            store.save_history([message])
            disk_text = store.history_path.read_text(encoding="utf-8")

        self.assertNotIn(secret, disk_text)
        self.assertIn("mode=ok", disk_text)
        self.assertIn(REDACTED_VALUE, disk_text)

    def test_screenshot_timestamp_filename_is_not_redacted_as_bank_card(self):
        for sample in (
            "屏幕截图 2026-11-16 023446.png",
            "Screenshot 2026-11-16 023446.png",
            "2026-11-16 023446",
        ):
            with self.subTest(sample=sample):
                self.assertEqual(redact_sensitive_text(sample), (sample, False))


if __name__ == "__main__":
    unittest.main()
