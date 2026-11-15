from __future__ import annotations

import ipaddress
import json
import re
import socket
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "web_tools.json"


@dataclass(frozen=True)
class WebToolsConfig:
    enabled: bool = True
    search_backend: str = "auto"
    region: str = "cn-zh"
    safesearch: str = "moderate"
    timeout: float = 20.0
    max_search_results: int = 6
    max_fetch_bytes: int = 2_000_000
    max_context_chars: int = 18_000
    max_redirects: int = 5
    user_agent: str = "Glossa/1.0 (read-only web tools)"

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> "WebToolsConfig":
        return cls(
            enabled=bool(raw.get("enabled", True)),
            search_backend=str(raw.get("search_backend") or "auto").strip(),
            region=str(raw.get("region") or "cn-zh").strip(),
            safesearch=str(raw.get("safesearch") or "moderate").strip(),
            timeout=max(3.0, min(float(raw.get("timeout", 20)), 60.0)),
            max_search_results=max(1, min(int(raw.get("max_search_results", 6)), 10)),
            max_fetch_bytes=max(64_000, min(int(raw.get("max_fetch_bytes", 2_000_000)), 5_000_000)),
            max_context_chars=max(1_000, min(int(raw.get("max_context_chars", 18_000)), 40_000)),
            max_redirects=max(0, min(int(raw.get("max_redirects", 5)), 10)),
            user_agent=str(raw.get("user_agent") or "Glossa/1.0 (read-only web tools)").strip(),
        )


def load_web_config(path: Path = CONFIG_PATH) -> WebToolsConfig:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        raw = payload.get("web_tools", payload)
        if not isinstance(raw, dict):
            raise ValueError("web_tools config must be an object")
        return WebToolsConfig.from_mapping(raw)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return WebToolsConfig()


def ok_result(reply: str, tool: str, **extra: Any) -> dict[str, Any]:
    return {"ok": True, "reply": reply, "emotion": "thinking", "tool": tool, **extra}


def error_result(reply: str, tool: str, error: str) -> dict[str, Any]:
    return {"ok": False, "reply": reply, "emotion": "annoyed", "tool": tool, "error": error}


def clean_search_query(query: str) -> str:
    return re.sub(r"\s+", " ", str(query or "").strip())[:500]


def clean_url_for_display(url: str) -> str:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path, parsed.query, ""))


def validate_public_url(
    raw_url: str,
    resolver: Callable[..., Iterable[tuple]] = socket.getaddrinfo,
) -> str:
    """Allow public HTTP(S) pages while blocking local-network SSRF targets."""
    text = str(raw_url or "").strip()
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        raise ValueError("invalid_url") from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError("unsupported_scheme")
    if not parsed.hostname:
        raise ValueError("missing_host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("credentials_not_allowed")

    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")):
        raise ValueError("local_host_blocked")

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("invalid_port") from exc
    if port not in {80, 443}:
        raise ValueError("non_web_port_blocked")

    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        addresses = [literal_ip]
    else:
        try:
            resolved = resolver(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError("dns_failed") from exc
        addresses = []
        for entry in resolved:
            try:
                addresses.append(ipaddress.ip_address(entry[4][0].split("%", 1)[0]))
            except (IndexError, ValueError, TypeError):
                continue

    if not addresses:
        raise ValueError("dns_empty")
    if any(not address.is_global for address in addresses):
        raise ValueError("private_address_blocked")

    path = parsed.path or "/"
    return urlunsplit((scheme, parsed.netloc, path, parsed.query, ""))


def truncate_text(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit].rstrip(), True


def normalize_web_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_page_text(data: bytes, content_type: str, encoding: str | None) -> tuple[str, str]:
    media_type = content_type.split(";", 1)[0].strip().lower()
    charset = encoding or "utf-8"
    text = data.decode(charset, errors="replace")

    if media_type in {"application/json", "application/ld+json"}:
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
        except json.JSONDecodeError:
            pass
        return "", normalize_web_text(text)

    is_html = media_type in {"text/html", "application/xhtml+xml"} or "<html" in text[:1000].lower()
    if not is_html:
        return "", normalize_web_text(text)

    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:
        raise RuntimeError("beautifulsoup4_not_installed") from exc

    soup = BeautifulSoup(text, "html.parser")
    title = normalize_web_text(soup.title.get_text(" ", strip=True)) if soup.title else ""
    for node in soup(["script", "style", "noscript", "svg", "template"]):
        node.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    return title, normalize_web_text(root.get_text("\n", strip=True))


class WebToolsProvider:
    def __init__(
        self,
        config: WebToolsConfig | None = None,
        resolver: Callable[..., Iterable[tuple]] = socket.getaddrinfo,
        http_get: Callable[..., Any] = requests.get,
    ):
        self.config = config or load_web_config()
        self.resolver = resolver
        self.http_get = http_get

    def status(self) -> dict[str, Any]:
        try:
            import ddgs  # noqa: F401
        except ImportError:
            search_available = False
        else:
            search_available = True
        try:
            import bs4  # noqa: F401
        except ImportError:
            fetch_available = False
        else:
            fetch_available = True
        return {
            "enabled": self.config.enabled,
            "mode": "read_only",
            "explicit_only": True,
            "search_available": search_available,
            "fetch_available": fetch_available,
            "operations": ["web_search", "web_fetch"],
        }

    def search(self, query: str, max_results: int | None = None) -> dict[str, Any]:
        if not self.config.enabled:
            return error_result("联网工具已在配置中关闭。", "web_search", "disabled")

        cleaned = clean_search_query(query)
        if len(cleaned) < 2:
            return error_result("请在 /web_search 后写清楚要查什么。", "web_search", "empty_query")
        try:
            requested_limit = int(max_results or self.config.max_search_results)
        except (TypeError, ValueError):
            requested_limit = self.config.max_search_results
        limit = max(1, min(requested_limit, self.config.max_search_results))

        try:
            raw_results = self._search_text(cleaned, limit)
        except ImportError:
            return error_result("缺少 ddgs，暂时不能联网搜索。", "web_search", "ddgs_not_installed")
        except Exception as exc:
            return error_result(f"联网搜索失败：{exc}", "web_search", exc.__class__.__name__)

        results: list[dict[str, str]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            url = clean_url_for_display(str(item.get("href") or item.get("url") or ""))
            if not url:
                continue
            results.append(
                {
                    "title": normalize_web_text(str(item.get("title") or "无标题"))[:300],
                    "url": url,
                    "snippet": normalize_web_text(str(item.get("body") or item.get("snippet") or ""))[:1200],
                }
            )
            if len(results) >= limit:
                break

        if not results:
            return ok_result(
                f"联网搜索了“{cleaned}”，没有得到可用结果。",
                "web_search",
                query=cleaned,
                results=[],
                pass_to_model=False,
            )

        blocks = []
        for index, item in enumerate(results, 1):
            blocks.append(
                f"[{index}] {item['title']}\nURL: {item['url']}\n摘要: {item['snippet'] or '（无摘要）'}"
            )
        context, truncated = truncate_text("\n\n".join(blocks), self.config.max_context_chars)
        return ok_result(
            f"联网找到 {len(results)} 条结果，正在核对资料。",
            "web_search",
            query=cleaned,
            results=results,
            context=context,
            truncated=truncated,
            pass_to_model=True,
            fetched_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        )

    def _search_text(self, query: str, max_results: int) -> list[dict[str, str]]:
        from ddgs import DDGS

        client = DDGS(timeout=int(self.config.timeout))
        try:
            return list(
                client.text(
                    query,
                    region=self.config.region,
                    safesearch=self.config.safesearch,
                    max_results=max_results,
                    backend=self.config.search_backend,
                )
            )
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()

    def fetch(self, url: str) -> dict[str, Any]:
        if not self.config.enabled:
            return error_result("联网工具已在配置中关闭。", "web_fetch", "disabled")

        current = str(url or "").strip()
        try:
            current = validate_public_url(current, self.resolver)
        except ValueError as exc:
            return error_result(f"这个网址不能读取：{exc}", "web_fetch", str(exc))

        response = None
        try:
            for redirect_count in range(self.config.max_redirects + 1):
                response = self.http_get(
                    current,
                    headers={
                        "User-Agent": self.config.user_agent,
                        "Accept": "text/html,application/xhtml+xml,application/json,text/plain;q=0.9,*/*;q=0.2",
                    },
                    timeout=(min(5.0, self.config.timeout), self.config.timeout),
                    allow_redirects=False,
                    stream=True,
                )
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    response.close()
                    response = None
                    if not location:
                        raise RuntimeError("redirect_without_location")
                    if redirect_count >= self.config.max_redirects:
                        raise RuntimeError("too_many_redirects")
                    current = validate_public_url(urljoin(current, location), self.resolver)
                    continue
                break

            if response is None:
                raise RuntimeError("empty_response")
            response.raise_for_status()

            content_type = str(response.headers.get("Content-Type") or "").lower()
            media_type = content_type.split(";", 1)[0].strip()
            allowed = (
                media_type.startswith("text/")
                or media_type in {"application/json", "application/ld+json", "application/xhtml+xml", "application/xml"}
                or not media_type
            )
            if not allowed:
                return error_result(
                    f"网页返回的是 {media_type or '未知二进制格式'}，当前只读取网页和文本。",
                    "web_fetch",
                    "unsupported_content_type",
                )

            declared_length = response.headers.get("Content-Length")
            if declared_length and int(declared_length) > self.config.max_fetch_bytes:
                return error_result("网页内容过大，已停止读取。", "web_fetch", "response_too_large")

            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_content(chunk_size=32_768):
                if not chunk:
                    continue
                size += len(chunk)
                if size > self.config.max_fetch_bytes:
                    return error_result("网页内容过大，已停止读取。", "web_fetch", "response_too_large")
                chunks.append(chunk)

            title, page_text = extract_page_text(b"".join(chunks), content_type, response.encoding)
            if not page_text:
                return error_result("网页读取成功，但没有提取到可读正文。", "web_fetch", "empty_content")
            context, truncated = truncate_text(page_text, self.config.max_context_chars)
            source_header = f"标题: {title or '无标题'}\nURL: {current}\n内容类型: {media_type or '未知'}\n\n"
            context, header_truncated = truncate_text(source_header + context, self.config.max_context_chars)
            truncated = truncated or header_truncated
            return ok_result(
                f"只读打开网页：{title or current}",
                "web_fetch",
                url=current,
                title=title,
                content_type=media_type,
                context=context,
                truncated=truncated,
                pass_to_model=True,
                fetched_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            )
        except (requests.RequestException, OSError, RuntimeError, ValueError) as exc:
            return error_result(f"网页读取失败：{exc}", "web_fetch", exc.__class__.__name__)
        finally:
            if response is not None:
                response.close()


web_tools_provider = WebToolsProvider()


def web_search(query: str, max_results: int | None = None) -> dict[str, Any]:
    return web_tools_provider.search(query, max_results)


def web_fetch(url: str) -> dict[str, Any]:
    return web_tools_provider.fetch(url)


def web_tools_status() -> dict[str, Any]:
    return web_tools_provider.status()
