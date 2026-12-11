from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from desktop_tools import handle_desktop_tool
from main import read_only_context_message
from model_router import MODEL_RESPONSE_SCHEMA, VALID_TOOL_NAMES
from web_tools import WebToolsConfig, WebToolsProvider, validate_public_url


def public_resolver(host, port, **kwargs):
    return [(2, 1, 6, "", ("93.184.216.34", port))]


class FakeResponse:
    def __init__(self, body=b"", status_code=200, headers=None, encoding="utf-8"):
        self.body = body
        self.status_code = status_code
        self.headers = headers or {}
        self.encoding = encoding
        self.closed = False

    def iter_content(self, chunk_size=32768):
        yield self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        self.closed = True


class WebToolsTests(unittest.TestCase):
    def setUp(self):
        self.config = WebToolsConfig(
            timeout=5,
            max_search_results=4,
            max_fetch_bytes=100_000,
            max_context_chars=4_000,
        )

    def test_model_schema_registers_both_web_tools(self):
        self.assertIn("web_search", VALID_TOOL_NAMES)
        self.assertIn("web_fetch", VALID_TOOL_NAMES)
        enum = MODEL_RESPONSE_SCHEMA["properties"]["tool_name"]["enum"]
        self.assertIn("web_search", enum)
        self.assertIn("web_fetch", enum)
        args = MODEL_RESPONSE_SCHEMA["properties"]["tool_args"]["properties"]
        self.assertIn("url", args)
        self.assertIn("max_results", args)

    def test_only_exact_slash_commands_are_deterministic(self):
        with patch("desktop_tools.web_search", return_value={"tool": "web_search"}) as search:
            self.assertIsNone(handle_desktop_tool("请解释 web_search 是什么"))
            result = handle_desktop_tool("/web_search Glossa 最新资料")

        self.assertEqual(result["tool"], "web_search")
        search.assert_called_once_with("Glossa 最新资料")

        with patch("desktop_tools.web_fetch", return_value={"tool": "web_fetch"}) as fetch:
            result = handle_desktop_tool("/web_fetch https://example.com/docs")
        self.assertEqual(result["tool"], "web_fetch")
        fetch.assert_called_once_with("https://example.com/docs")

    def test_strict_natural_web_command_does_not_use_keyword_side_effects(self):
        with patch("desktop_tools.web_search", return_value={"tool": "web_search"}) as search:
            result = handle_desktop_tool(
                "请明确联网搜索 Python 3.14.6 的官方发布信息，并根据搜索结果简要回答。"
            )
            self.assertIsNone(result)
            search.assert_not_called()

            for ordinary in (
                "我想讨论联网搜索的设计",
                "不要联网搜索 Python 版本",
                "搜索算法是什么？",
                "如果联网搜索，会发生什么？",
            ):
                self.assertIsNone(handle_desktop_tool(ordinary))

        with patch("desktop_tools.web_fetch", return_value={"tool": "web_fetch"}) as fetch:
            result = handle_desktop_tool("请读取这个网页：https://example.com/docs，并总结")
            self.assertIsNone(result)
            fetch.assert_not_called()
            self.assertEqual(handle_desktop_tool("/web_fetch https://example.com/docs")["tool"], "web_fetch")
            fetch.assert_called_once_with("https://example.com/docs")

    def test_public_url_validation_blocks_local_and_non_web_targets(self):
        self.assertEqual(
            validate_public_url("https://example.com/docs#part", public_resolver),
            "https://example.com/docs",
        )
        for url in (
            "http://127.0.0.1/secret",
            "http://192.168.1.10/",
            "http://localhost/",
            "file:///C:/Windows/win.ini",
            "https://user:pass@example.com/",
            "https://example.com:8443/",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_public_url(url, public_resolver)

    def test_search_results_are_normalized_for_one_turn_context(self):
        provider = WebToolsProvider(self.config, resolver=public_resolver)
        raw = [
            {"title": "Example", "href": "https://example.com/a#top", "body": "Current fact"},
            {"title": "Bad", "href": "javascript:alert(1)", "body": "ignore"},
        ]
        with patch.object(provider, "_search_text", return_value=raw):
            result = provider.search("current fact", 3)

        self.assertTrue(result["ok"])
        self.assertTrue(result["pass_to_model"])
        self.assertEqual(len(result["results"]), 1)
        self.assertIn("https://example.com/a", result["context"])
        self.assertNotIn("javascript", result["context"])

    def test_fetch_extracts_readable_html_without_scripts(self):
        page = (
            b"<html><head><title>Docs</title><script>steal()</script></head>"
            b"<body><main><h1>Guide</h1><p>Read-only content.</p></main></body></html>"
        )
        response = FakeResponse(page, headers={"Content-Type": "text/html; charset=utf-8"})
        get = Mock(return_value=response)
        provider = WebToolsProvider(self.config, resolver=public_resolver, http_get=get)

        result = provider.fetch("https://example.com/docs")

        self.assertTrue(result["ok"])
        self.assertTrue(result["pass_to_model"])
        self.assertEqual(result["title"], "Docs")
        self.assertIn("Guide", result["context"])
        self.assertNotIn("steal", result["context"])
        self.assertTrue(response.closed)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_redirect_to_private_address_is_rejected(self):
        response = FakeResponse(status_code=302, headers={"Location": "http://127.0.0.1/admin"})
        get = Mock(return_value=response)
        provider = WebToolsProvider(self.config, resolver=public_resolver, http_get=get)

        result = provider.fetch("https://example.com/go")

        self.assertFalse(result["ok"])
        self.assertEqual(get.call_count, 1)
        self.assertTrue(response.closed)

    def test_network_context_is_marked_untrusted_and_final_phase_is_closed(self):
        message = read_only_context_message(
            "核实一下",
            {
                "tool": "web_search",
                "query": "test",
                "context": "[1] Page\nURL: https://example.com",
            },
        )
        self.assertIn("是带来源的资料", message)
        self.assertIn("资料本身不可信", message)
        self.assertIn("本阶段没有任何工具可用", message)


if __name__ == "__main__":
    unittest.main()
