from __future__ import annotations

import base64
import ctypes
import importlib.util
import json
import logging
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

from model_router import ModelRouter, ModelRouterError
from privacy import redact_sensitive_text

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "screen_context.json"
DEBUG_DIR = Path(tempfile.gettempdir()) / "GlossaScreenContext"
DEBUG_RETENTION_SECONDS = 60 * 60

LOGGER = logging.getLogger("glossa.screen_context")

PRIVATE_CHAT_MARKERS = {
    "微信",
    "wechat",
    "qq",
    "telegram",
    "discord",
    "slack",
    "teams",
    "钉钉",
    "dingtalk",
    "飞书",
    "lark",
}


class ScreenCaptureError(RuntimeError):
    pass


class ExternalWindowUnavailable(ScreenCaptureError):
    """Falling back to the composed desktop would capture Glossa again."""


class OCRUnavailableError(RuntimeError):
    pass


class OCRProcessingError(RuntimeError):
    pass


@dataclass(frozen=True)
class ScreenContextConfig:
    enabled: bool = True
    capture_mode: str = "active_window_first"
    cache_seconds: float = 10.0
    save_debug_screenshot: bool = False
    ocr_engine: str = "auto"
    max_ocr_chars: int = 4000
    max_summary_chars: int = 1200
    vision_enabled: bool = True
    auto_remote_images: bool = False
    max_vision_chars: int = 900


@dataclass
class ScreenCapture:
    image: Any
    capture_mode: str
    window_title: str = ""
    application: str = ""


@dataclass
class OCRExtraction:
    text: str
    engine: str


@dataclass
class ScreenContextResult:
    ok: bool
    captured_at: str
    capture_succeeded: bool = False
    capture_mode: str = "none"
    window_title: str = ""
    application: str = ""
    ocr_succeeded: bool = False
    ocr_engine: str = "none"
    ocr_text: str = ""
    vision_succeeded: bool = False
    vision_engine: str = ""
    vision_description: str = ""
    # Private turn data, never serialized into receipts, history, debug logs or shared cache.
    image_b64: str = field(default="", repr=False, compare=False)
    vision_error: str | None = None
    summary: str = ""
    sensitive_content_omitted: bool = False
    incomplete: bool = True
    cached: bool = False
    error: str | None = None

    def prompt_context(self) -> str:
        public = self.public_metadata()
        title = public["screen_context_window_title"] or "未能获取"
        application = public["screen_context_application"] or "未能获取"
        status = "成功" if self.ok else "不可用"
        text = self.ocr_text or "（没有可安全使用的 OCR 文本）"
        vision = self.vision_description or "（没有可用的视觉描述）"
        if self.image_b64:
            vision = "本轮用户消息的最后一张图片就是本次屏幕实拍。请直接从这张图读取颜色、形状、布局和文字。OCR 只作辅助。"
        elif self.vision_error:
            vision = "未取得画面描述，仅能依据 OCR 和窗口信息，不能推测图形、颜色或位置。"
        summary = self.summary or "（没有可用摘要）"
        sensitive = "是，相关内容已省略或打码" if self.sensitive_content_omitted else "未检测到"
        return (
            f"截图时间：{self.captured_at}\n"
            f"读取状态：{status}\n"
            f"捕获范围：{self.capture_mode}\n"
            f"读取窗口标题：{title}\n"
            f"应用名称：{application}\n"
            f"OCR 引擎：{self.ocr_engine}\n"
            f"视觉模型：{self.vision_engine or '未启用'}\n"
            f"OCR 文本敏感内容处理：{sensitive}\n"
            f"识别提示：屏幕识别可能不完整；不可用原因：{self.error or '无'}\n"
            f"屏幕摘要：{summary}\n"
            "--- 脱敏后的主要 OCR 文本开始 ---\n"
            f"{text}\n"
            "--- 脱敏后的主要 OCR 文本结束 ---\n"
            "--- 视觉模型描述开始（画面布局、图形、图片等；非逐字文本）---\n"
            f"{vision}\n"
            "--- 视觉模型描述结束 ---"
        )

    def public_metadata(self) -> dict[str, Any]:
        if ScreenContextProvider._looks_like_private_chat(self.window_title, self.application):
            safe_title = "私密窗口（标题已隐藏）"
            safe_application = ""
        else:
            safe_title, _ = redact_sensitive_text(self.window_title)
            safe_application, _ = redact_sensitive_text(self.application)
            safe_title = re.sub(r"\s+", " ", safe_title).strip()[:240]
            safe_application = re.sub(r"\s+", " ", safe_application).strip()[:120]
        return {
            "screen_context_triggered": True,
            "screen_context_ok": self.ok,
            "screen_context_cached": self.cached,
            "screen_context_capture_succeeded": self.capture_succeeded,
            "screen_context_capture_mode": self.capture_mode,
            "screen_context_ocr_succeeded": self.ocr_succeeded,
            "screen_context_ocr_engine": self.ocr_engine,
            "screen_context_ocr_chars": len(self.ocr_text),
            "screen_context_vision_succeeded": self.vision_succeeded,
            "screen_context_vision_engine": self.vision_engine,
            "screen_context_image_attached": bool(self.image_b64),
            "screen_context_vision_mode": ("native" if self.image_b64 else "description" if self.vision_succeeded
                                           else "ocr_only" if self.ocr_text else "unavailable"),
            "screen_context_vision_error": self.vision_error,
            "screen_context_vision_chars": len(self.vision_description),
            "screen_context_summary_chars": len(self.summary),
            "screen_context_sensitive_omitted": self.sensitive_content_omitted,
            "screen_context_timestamp": self.captured_at,
            "screen_context_error": self.error,
            "screen_context_window_title": safe_title,
            "screen_context_application": safe_application,
        }


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _bounded_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(number, maximum))


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(number, maximum))


def load_screen_context_config(path: Path = CONFIG_PATH) -> ScreenContextConfig:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        LOGGER.warning("screen_context config_load_failed; using safe defaults")
        return ScreenContextConfig()

    raw = payload.get("screen_context", payload)
    if not isinstance(raw, dict):
        return ScreenContextConfig()

    capture_mode = str(raw.get("capture_mode", "active_window_first")).strip().lower()
    if capture_mode not in {"active_window_first", "active_window", "full_screen"}:
        capture_mode = "active_window_first"

    ocr_engine = str(raw.get("ocr_engine", "auto")).strip().lower()
    if ocr_engine not in {"auto", "rapidocr", "pytesseract", "none"}:
        ocr_engine = "auto"

    return ScreenContextConfig(
        enabled=_as_bool(raw.get("enabled"), True),
        capture_mode=capture_mode,
        cache_seconds=_bounded_float(raw.get("cache_seconds"), 10.0, 0.0, 60.0),
        save_debug_screenshot=_as_bool(raw.get("save_debug_screenshot"), False),
        ocr_engine=ocr_engine,
        max_ocr_chars=_bounded_int(raw.get("max_ocr_chars"), 4000, 200, 20000),
        max_summary_chars=_bounded_int(raw.get("max_summary_chars"), 1200, 100, 6000),
        vision_enabled=_as_bool(raw.get("vision_enabled"), True),
        auto_remote_images=_as_bool(raw.get("auto_remote_images"), False),
        max_vision_chars=_bounded_int(raw.get("max_vision_chars"), 900, 100, 4000),
    )


class ScreenContextProvider:
    def __init__(
        self,
        config: ScreenContextConfig | None = None,
        config_path: Path = CONFIG_PATH,
        model_router: ModelRouter | None = None,
    ):
        self.config_path = config_path
        self.config = config or load_screen_context_config(config_path)
        self._model_router = model_router
        self._cache: ScreenContextResult | None = None
        self._cache_time = 0.0
        self._operation_lock = threading.Lock()
        self._engine_lock = threading.Lock()
        self._rapidocr = None

        self._cleanup_debug_screenshots()

    def reload(self) -> None:
        self.config = load_screen_context_config(self.config_path)
        self.clear_cache()

    def clear_cache(self) -> None:
        with self._operation_lock:
            self._cache = None
            self._cache_time = 0.0

    def status(self) -> dict[str, Any]:
        vision_available = bool(self._model_router and self._model_router.has_vision())
        return {
            "enabled": self.config.enabled,
            "capture_mode": self.config.capture_mode,
            "cache_seconds": self.config.cache_seconds,
            "save_debug_screenshot": self.config.save_debug_screenshot,
            "configured_ocr_engine": self.config.ocr_engine,
            "available_ocr_engines": self.available_ocr_engines(),
            "max_ocr_chars": self.config.max_ocr_chars,
            "max_summary_chars": self.config.max_summary_chars,
            "vision_enabled": self.config.vision_enabled,
            "auto_remote_images": self.config.auto_remote_images,
            "vision_available": vision_available,
            "vision_model": self._model_router.vision_config().model_name if vision_available else None,
            "max_vision_chars": self.config.max_vision_chars,
        }

    def available_ocr_engines(self) -> list[str]:
        engines: list[str] = []
        if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
            engines.append("rapidocr")
        if importlib.util.find_spec("pytesseract") is not None and shutil.which("tesseract"):
            engines.append("pytesseract")
        return engines

    def capture_screen(self) -> ScreenCapture:
        _, image_grab = self._import_pillow()
        try:
            title, application, _ = self._active_window_metadata()
        except Exception:
            title, application = "", ""
        image = image_grab.grab(all_screens=True).convert("RGB")
        return ScreenCapture(
            image=image,
            capture_mode="full_screen",
            window_title=title,
            application=application,
        )

    def capture_active_window(self) -> ScreenCapture:
        import win32process
        from screen_windows import external_window, is_glossa_process, window_image

        title, application, hwnd = self._active_window_metadata()
        if not hwnd:
            raise ScreenCaptureError("active_window_unavailable")
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if is_glossa_process(pid):
            try:
                target = external_window(pid)
                if not target:
                    raise ExternalWindowUnavailable("no_external_window")
                title, application = self._window_metadata(target)
                image = window_image(target)
            except (ExternalWindowUnavailable, PermissionError):
                raise
            except Exception as exc:
                raise ExternalWindowUnavailable("external_window_unreadable") from exc
            return ScreenCapture(image, "external_window", title, application)

        try:
            image = window_image(hwnd)
        except PermissionError:
            raise
        except (OSError, ValueError):
            # Some GPU-backed windows only appear in the composed desktop.
            # The foreground must still be the external application we selected.
            if self._active_window_metadata()[2] != hwnd:
                raise ExternalWindowUnavailable("foreground_changed")
            left, top, right, bottom = self._window_rect(hwnd)
            if not (8 <= right - left <= 20000 and 8 <= bottom - top <= 20000):
                raise ScreenCaptureError("active_window_invalid_bounds")
            _, grab = self._import_pillow()
            image = grab.grab(bbox=(left, top, right, bottom), all_screens=True).convert("RGB")
            if self._active_window_metadata()[2] != hwnd:
                raise ExternalWindowUnavailable("foreground_changed")
        return ScreenCapture(image, "active_window", title, application)

    def extract_text_from_image(self, image: Any) -> OCRExtraction:
        configured = self.config.ocr_engine
        if configured == "none":
            raise OCRUnavailableError("ocr_disabled")

        candidates = [configured] if configured != "auto" else ["rapidocr", "pytesseract"]
        available = set(self.available_ocr_engines())
        attempted = False
        failures: list[str] = []

        for engine_name in candidates:
            if engine_name not in available:
                continue
            attempted = True
            try:
                if engine_name == "rapidocr":
                    text = self._extract_with_rapidocr(image)
                else:
                    text = self._extract_with_pytesseract(image)
            except Exception as exc:
                failures.append(f"{engine_name}:{exc.__class__.__name__}")
                continue
            return OCRExtraction(text=text.strip(), engine=engine_name)

        if not attempted:
            raise OCRUnavailableError("no_local_ocr_engine")
        raise OCRProcessingError(",".join(failures) or "ocr_failed")

    def summarize_screen_context(
        self,
        ocr_text: str,
        window_title: str,
        application: str,
        error: str | None = None,
    ) -> str:
        location = ""
        if window_title and application:
            location = f"本次读取的窗口为“{window_title}”（{application}）。"
        elif window_title:
            location = f"本次读取的窗口为“{window_title}”。"
        elif application:
            location = f"当前应用为 {application}。"

        if not ocr_text:
            detail = "本地 OCR 没有提供可用文字，不能据此判断屏幕细节。"
            if error == "sensitive_content_omitted":
                detail = "检测到可能的私密聊天或敏感内容，具体文字已省略。"
            return (location + detail)[: self.config.max_summary_chars]

        compact_lines: list[str] = []
        seen: set[str] = set()
        for line in ocr_text.splitlines():
            compact = re.sub(r"\s+", " ", line).strip()
            key = compact.casefold()
            if not compact or key in seen:
                continue
            compact_lines.append(compact)
            seen.add(key)

        preview = "；".join(compact_lines)
        summary = f"{location}OCR 识别到 {len(compact_lines)} 行主要文字：{preview}"
        if len(summary) > self.config.max_summary_chars:
            summary = summary[: self.config.max_summary_chars - 1].rstrip() + "…"
        return summary

    def get_screen_context(self, force_refresh: bool = False, *, image_model: str = "") -> ScreenContextResult:
        now = time.monotonic()
        with self._operation_lock:
            if (
                not image_model and not force_refresh
                and self._cache is not None
                and now - self._cache_time <= self.config.cache_seconds
            ):
                cached = replace(self._cache, cached=True)
                self._log_result(cached)
                return cached

            try:
                result = self._read_screen_context(image_model=image_model)
            except Exception as exc:
                result = ScreenContextResult(
                    ok=False,
                    captured_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                    summary="屏幕读取模块暂时不可用。",
                    error=f"internal_error:{exc.__class__.__name__}",
                )
            # Never reuse pixels across users, turns, provider changes or a failed read.
            self._cache = replace(result, cached=False) if not image_model and result.ok else None
            self._cache_time = time.monotonic()
            self._log_result(result)
            return result

    def _read_screen_context(self, *, image_model: str = "") -> ScreenContextResult:
        captured_at = datetime.now().astimezone().isoformat(timespec="seconds")
        if not self.config.enabled:
            return ScreenContextResult(
                ok=False,
                captured_at=captured_at,
                summary="屏幕上下文功能已在配置中关闭。",
                error="screen_context_disabled",
            )

        try:
            capture = self._capture_for_mode()
            if capture.image.getbbox() is None:
                # The composited desktop can be blank even if ImageGrab succeeded.
                return ScreenContextResult(ok=False, captured_at=captured_at,
                                           capture_mode=capture.capture_mode,
                                           summary="窗口只返回了全黑画面，无法确认显示内容。",
                                           error="blank_screen_frame")
        except ExternalWindowUnavailable as exc:
            detail = {
                "no_external_window": "Glossa 位于前台，当前桌面没有可读取的其他应用窗口。",
                "external_window_unreadable": "Glossa 位于前台，其后的应用窗口未返回可用画面。",
                "foreground_changed": "截图时前台窗口发生了变化，未取得目标窗口的画面。",
            }
            return ScreenContextResult(ok=False, captured_at=captured_at,
                                       summary=detail[str(exc)], error=str(exc))
        except Exception as exc:
            error = f"capture_failed:{exc.__class__.__name__}"
            return ScreenContextResult(
                ok=False,
                captured_at=captured_at,
                summary="当前无法捕获屏幕内容。",
                error=error,
            )

        from temporary_session import privacy_active
        if self.config.save_debug_screenshot and not privacy_active():
            self._save_debug_screenshot(capture.image)

        ocr_text = ""
        ocr_succeeded = False
        ocr_engine = "none"
        ocr_error: str | None = None
        sensitive = False

        try:
            extraction = self.extract_text_from_image(capture.image)
        except OCRUnavailableError:
            ocr_error = "ocr_unavailable"
        except Exception as exc:
            ocr_engine = self.config.ocr_engine
            ocr_error = f"ocr_failed:{exc.__class__.__name__}"
        else:
            ocr_succeeded = bool(extraction.text)
            ocr_engine = extraction.engine
            safe_text, sensitive = redact_sensitive_text(extraction.text)
            ocr_text = safe_text[: self.config.max_ocr_chars].rstrip()
            ocr_error = None if ocr_text else "ocr_no_text"

        # Vision runs independently of OCR success/failure: a vision model can describe layout,
        # graphics, charts and images even when OCR has nothing to extract (or isn't installed).
        vision_succeeded = False
        vision_engine = ""
        vision_description = ""
        vision_error: str | None = None

        image_b64 = ""
        if not self.config.vision_enabled:
            vision_error = "vision_disabled"
        elif image_model:
            # Reuse the chat model's own vision projection. Loading another set of
            # weights here evicts the model that just made the tool call.
            try:
                image_b64 = self._encode_image_b64(capture.image)
                vision_engine = image_model
            except (OSError, ValueError, TypeError) as exc:
                vision_error = f"image_encode_failed:{type(exc).__name__}"
        elif self._model_router is None or not self._model_router.has_vision():
            vision_error = "vision_model_not_configured"
        else:
            try:
                model_name, description = self._describe_with_vision(capture.image)
            except Exception as exc:
                vision_error = f"vision_failed:{exc.__class__.__name__}"
            else:
                safe_description, description_redacted = redact_sensitive_text(description)
                sensitive |= description_redacted
                vision_description = safe_description[: self.config.max_vision_chars].rstrip()
                vision_engine = model_name
                vision_succeeded = bool(vision_description)
                if not vision_succeeded:
                    vision_error = "vision_no_text"

        # The title and executable already have separate, redacted fields.
        summary = self.summarize_screen_context(ocr_text, "", "", ocr_error)
        if image_b64 and not ocr_text:
            summary = "本地 OCR 未读出文字，请直接查看所附画面。"
        # vision_description is already carried as its own bounded section in
        # prompt_context(); duplicating it inside summary wastes context and can
        # make the text model overweight one visual interpretation.

        ok = bool(image_b64 or ocr_text or vision_succeeded)
        combined_error = None if ok else (ocr_error or vision_error)

        return ScreenContextResult(
            ok=ok,
            captured_at=captured_at,
            capture_succeeded=True,
            capture_mode=capture.capture_mode,
            window_title=capture.window_title,
            application=capture.application,
            ocr_succeeded=ocr_succeeded,
            ocr_engine=ocr_engine,
            ocr_text=ocr_text,
            vision_succeeded=vision_succeeded,
            vision_engine=vision_engine,
            vision_description=vision_description,
            image_b64=image_b64,
            vision_error=vision_error,
            summary=summary,
            sensitive_content_omitted=sensitive,
            incomplete=True,
            error=combined_error,
        )

    def _describe_with_vision(self, image: Any) -> tuple[str, str]:
        """Ask the configured vision model to describe a captured screen image.

        Returns (model_name, description). Raises on any failure; callers treat that as
        "vision unavailable this round" and fall back to whatever OCR produced.
        """
        if self._model_router is None or not self._model_router.has_vision():
            raise ModelRouterError("vision_model_not_configured")

        image_b64 = self._encode_image_b64(image)
        prompt = (
            "请客观描述这张截图的视觉内容：整体布局、可见的图形/图片/图表/图标、界面元素、颜色和状态提示等。"
            "如果截图中包含大段文字，只概述其性质（例如“一段代码”“一篇文章”“一个报错弹窗”），不要逐字抄写文字内容，"
            "文字已经由另一条 OCR 通道单独处理。只描述客观可见的内容，不要猜测未显示的信息。"
            "用简洁的中文段落回答，不要使用 Markdown、列表或代码块。"
        )
        description = self._model_router.describe_image(image_b64, prompt)
        return self._model_router.vision_config().model_name, description

    @staticmethod
    def _encode_image_b64(image: Any) -> str:
        buffer = BytesIO()
        # Bound a 4K/multi-display frame before encoding. OCR uses the original pixels.
        if image.width * image.height > 2560 * 1440 or max(image.size) > 4096:
            from PIL import Image
            image = image.copy()
            scale = min((2560 * 1440 / (image.width * image.height)) ** .5, 4096 / max(image.size))
            image.thumbnail((max(1, int(image.width * scale)), max(1, int(image.height * scale))),
                            Image.Resampling.LANCZOS)
        image.convert("RGB").save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("ascii")

    def _capture_for_mode(self) -> ScreenCapture:
        if self.config.capture_mode == "full_screen":
            return self.capture_screen()

        try:
            return self.capture_active_window()
        except (ExternalWindowUnavailable, PermissionError):
            raise
        except Exception:
            if self.config.capture_mode == "active_window":
                raise
            return self.capture_screen()

    @staticmethod
    def _import_pillow():
        try:
            from PIL import Image, ImageGrab
        except ImportError as exc:
            raise ScreenCaptureError("pillow_unavailable") from exc
        return Image, ImageGrab

    def _extract_with_rapidocr(self, image: Any) -> str:
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR

        with self._engine_lock:
            if self._rapidocr is None:
                self._rapidocr = RapidOCR()
            engine = self._rapidocr

        output = engine(np.asarray(image.convert("RGB")))
        items = output[0] if isinstance(output, tuple) else output
        lines: list[str] = []
        for item in items or []:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                value = str(item[1]).strip()
                if value:
                    lines.append(value)
        return "\n".join(lines)

    @staticmethod
    def _extract_with_pytesseract(image: Any) -> str:
        import pytesseract

        try:
            return str(pytesseract.image_to_string(image, lang="chi_sim+eng"))
        except Exception:
            return str(pytesseract.image_to_string(image))

    @staticmethod
    def _active_window_metadata() -> tuple[str, str, int]:
        try:
            import win32gui
        except ImportError as exc:
            raise ScreenCaptureError("pywin32_unavailable") from exc

        hwnd = int(win32gui.GetForegroundWindow() or 0)
        if not hwnd:
            return "", "", 0
        title, application = ScreenContextProvider._window_metadata(hwnd)
        return title, application, hwnd

    @staticmethod
    def _window_metadata(hwnd: int) -> tuple[str, str]:
        import win32gui
        import win32process

        title = str(win32gui.GetWindowText(hwnd) or "").strip()
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            application = ScreenContextProvider._application_name(pid)
        except Exception:
            application = ""
        return title, application

    @staticmethod
    def _application_name(pid: int) -> str:
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return ""
            return Path(buffer.value).name
        finally:
            kernel32.CloseHandle(handle)

    @staticmethod
    def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
        from ctypes import wintypes

        rect = wintypes.RECT()
        try:
            result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(hwnd),
                9,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
        except (AttributeError, OSError):
            result = -1

        if result == 0:
            return rect.left, rect.top, rect.right, rect.bottom

        import win32gui

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        return int(left), int(top), int(right), int(bottom)

    @staticmethod
    def _looks_like_private_chat(title: str, application: str) -> bool:
        combined = f"{title} {application}".casefold()
        return any(marker in combined for marker in PRIVATE_CHAT_MARKERS)

    def _save_debug_screenshot(self, image: Any) -> None:
        from temporary_session import privacy_active
        if privacy_active():
            return
        try:
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            self._cleanup_debug_screenshots()
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            image.save(DEBUG_DIR / f"screen_context_{stamp}.png")
        except Exception as exc:
            LOGGER.warning("screen_context debug_save_failed error=%s", exc.__class__.__name__)

    @staticmethod
    def _cleanup_debug_screenshots() -> None:
        if not DEBUG_DIR.exists():
            return
        cutoff = time.time() - DEBUG_RETENTION_SECONDS
        for path in DEBUG_DIR.glob("screen_context_*.png"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                continue

    @staticmethod
    def _log_result(result: ScreenContextResult) -> None:
        LOGGER.info(
            "screen_context triggered=true cached=%s capture_success=%s ocr_chars=%d "
            "vision_ok=%s vision_chars=%d summary_chars=%d status=%s native_image=%s vision_error=%s",
            result.cached,
            result.capture_succeeded,
            len(result.ocr_text),
            result.vision_succeeded,
            len(result.vision_description),
            len(result.summary),
            result.error or "ok", bool(result.image_b64), result.vision_error or "none",
        )
