"""Native Windows helpers for selecting and reading a screen-context window."""

import ctypes
import os
import struct
from contextlib import ExitStack
from ctypes import wintypes

import pywintypes
import win32con
import win32event
import win32gui
import win32process
from PIL import Image


def _desktop_marker(pid: int) -> str:
    return rf"Local\GlossaDesktopProcess-{pid}"


def register_desktop_process():
    """Keep the returned handle open for the lifetime of the Qt desktop."""
    return win32event.CreateMutex(None, False, _desktop_marker(os.getpid()))


def is_glossa_process(pid: int) -> bool:
    try:
        marker = win32event.OpenMutex(win32con.SYNCHRONIZE, False, _desktop_marker(pid))
    except pywintypes.error as exc:
        if exc.winerror == 2:  # ERROR_FILE_NOT_FOUND
            return False
        raise
    marker.Close()
    return True


def external_window(glossa_pid: int) -> int:
    """First ordinary visible application in desktop Z order."""
    windows = []
    win32gui.EnumWindows(lambda hwnd, _: windows.append(hwnd) or True, None)
    for hwnd in windows:
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                continue
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == glossa_pid or not win32gui.GetWindowText(hwnd):
                continue
            if win32gui.GetClassName(hwnd) in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
                continue
            style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if style & (win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE):
                continue
            cloaked = wintypes.DWORD()
            # DWMWA_CLOAKED includes windows on other virtual desktops.
            ctypes.windll.dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            if not cloaked.value and not is_glossa_process(pid):
                return hwnd
        except pywintypes.error:
            continue  # The window may have closed during enumeration.
    return 0


def window_image(hwnd: int) -> Image.Image:
    """Ask this window to paint itself, including content covered by the pet."""
    handle = wintypes.HWND(hwnd)
    user32 = ctypes.windll.user32
    affinity = wintypes.DWORD()
    if user32.GetWindowDisplayAffinity(handle, ctypes.byref(affinity)) and affinity.value:
        raise PermissionError("window_capture_restricted")
    # A window owned by this calling thread can process WM_PRINT inline.
    # IsHungAppWindow also flags healthy threads that were busy loading a model.
    owner_thread, _ = win32process.GetWindowThreadProcessId(hwnd)
    if owner_thread != ctypes.windll.kernel32.GetCurrentThreadId() and user32.IsHungAppWindow(handle):
        raise OSError("window_unresponsive")
    with ExitStack() as cleanup:
        # Match the target's physical pixels on mixed-DPI desktops.
        set_dpi = user32.SetThreadDpiAwarenessContext
        set_dpi.restype = wintypes.HANDLE
        old_dpi = set_dpi(wintypes.HANDLE(-4))  # PER_MONITOR_AWARE_V2
        if old_dpi:
            cleanup.callback(set_dpi, wintypes.HANDLE(old_dpi))
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width, height = right - left, bottom - top
        if not (8 <= width <= 20000 and 8 <= height <= 20000):
            raise ValueError("invalid_window_size")
        dc = win32gui.GetDC(0)
        cleanup.callback(win32gui.ReleaseDC, 0, dc)
        memory = win32gui.CreateCompatibleDC(dc)
        cleanup.callback(win32gui.DeleteDC, memory)
        bitmap = win32gui.CreateCompatibleBitmap(dc, width, height)
        cleanup.callback(win32gui.DeleteObject, bitmap)
        # Request a top-down 32-bit BI_RGB DIB, independent of the display depth.
        info = ctypes.create_string_buffer(struct.pack("<IiiHH6I", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0))
        pixels = ctypes.create_string_buffer(4 * width * height)
        for attempt in range(2):
            if attempt:
                # Occluded windows can supply a black frame on the first paint.
                ctypes.windll.dwmapi.DwmFlush()
            previous = win32gui.SelectObject(memory, bitmap)
            try:
                # PW_RENDERFULLCONTENT includes the application chrome and DWM content.
                if not user32.PrintWindow(handle, wintypes.HDC(memory), 2):
                    raise OSError("window_render_failed")
            finally:
                win32gui.SelectObject(memory, previous)
            lines = ctypes.windll.gdi32.GetDIBits(wintypes.HDC(dc), wintypes.HBITMAP(int(bitmap)),
                                                  0, height, pixels, info, 0)
            if lines != height:
                raise OSError("empty_window_bitmap")
            image = Image.frombytes("RGB", (width, height), pixels, "raw", "BGRX")
            if image.getbbox() is not None:
                return image
        raise OSError("blank_window_frame")
