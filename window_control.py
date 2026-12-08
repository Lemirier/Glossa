"""Directed Windows client-area input. Never send global mouse or keyboard input."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import secrets
from contextlib import closing

import pywintypes
import win32api
import win32con as con
import win32gui as gui
import win32process

from screen_windows import is_glossa_process


_PROP = "Glossa.SelectedWindow.v1"
_user = ct.WinDLL("user32", use_last_error=True)
_user.SetPropW.argtypes = [wt.HWND, wt.LPCWSTR, wt.HANDLE]
_user.GetPropW.argtypes = [wt.HWND, wt.LPCWSTR]
_user.GetPropW.restype = wt.HANDLE
_query_image = ct.WinDLL("kernel32", use_last_error=True).QueryFullProcessImageNameW
_query_image.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD)]
_send = _user.SendMessageTimeoutW
_send.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ct.POINTER(ct.c_size_t)]
_send.restype = wt.LPARAM
_EXCLUDED = set("""explorer taskmgr regedit mmc consent credentialuibroker systemsettings control
    windowssecurity securityhealthsystray devenv code cursor wt windowsterminal openconsole conhost
    cmd powershell powershell_ise pwsh bash wsl mintty wezterm-gui putty mstsc msrdc
    chrome chromium msedge firefox brave opera vivaldi rundll32 applicationframehost""".split())


def _identity(hwnd):
    try:
        return _window_identity(hwnd)
    except pywintypes.error as exc:
        raise ValueError("窗口已关闭或 Windows 拒绝了访问。") from exc


def _window_identity(hwnd):
    if (not gui.IsWindow(hwnd) or not gui.IsWindowVisible(hwnd)
            or gui.GetAncestor(hwnd, 2) != hwnd or not gui.IsWindowEnabled(hwnd)):
        raise ValueError("所选窗口已关闭或不可操作。")
    title = gui.GetWindowText(hwnd)
    cls = gui.GetClassName(hwnd)
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    if (not title or pid == os.getpid() or is_glossa_process(pid)
            or cls in {"#32770", "ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "Progman",
                       "WorkerW", "Shell_TrayWnd"} or cls.startswith("Chrome_WidgetWin")
            or gui.GetWindowLong(hwnd, con.GWL_EXSTYLE) & (con.WS_EX_TOOLWINDOW | con.WS_EX_NOACTIVATE)):
        raise ValueError("请选择普通应用主窗口。")
    with closing(win32api.OpenProcess(0x1000, False, pid)) as process:
        length = wt.DWORD(32768)
        image = ct.create_unicode_buffer(length.value)
        if not _query_image(int(process), 0, image, ct.byref(length)):
            raise OSError("无法确认窗口所属应用。")
    exe = Path(image.value).stem.lower()
    if exe in _EXCLUDED:
        raise ValueError("该系统、浏览器或命令窗口不支持桌面控制。")
    return pid, exe, title


def windows():
    items = []
    def visit(hwnd, _):
        try:
            pid, exe, title = _identity(hwnd)
            items.append((hwnd, pid, f"{title}  ({exe})"))
        except (pywintypes.error, OSError, ValueError):
            pass
        return True
    gui.EnumWindows(visit, None)
    return items


def select_window(hwnd, expected_pid):
    pid, exe, _ = _identity(hwnd)
    stamp = secrets.randbelow(0x7ffffffe) + 1
    if pid != expected_pid or not _user.SetPropW(hwnd, _PROP, stamp):
        raise ValueError("窗口已更换，或当前进程无权操作它。")
    return {"hwnd": hwnd, "pid": pid, "exe": exe, "stamp": stamp}


def verified_window(choice):
    if not choice or not isinstance(choice, dict):
        raise ValueError("尚未选择窗口。可用 request_permission 申请本轮窗口操作。")
    hwnd = choice["hwnd"]
    pid, exe, title = _identity(hwnd)
    if (pid != choice["pid"] or exe != choice["exe"]
            or _user.GetPropW(hwnd, _PROP) != choice["stamp"]):
        raise ValueError("窗口授权已失效，请重新选择。")
    return hwnd, title


def _edit(hwnd):
    cls = gui.GetClassName(hwnd).casefold()
    return cls == "edit" or cls.startswith("richedit")


def _password(hwnd):
    return _edit(hwnd) and gui.GetWindowLong(hwnd, con.GWL_STYLE) & con.ES_PASSWORD


def _child(root, hwnd, pid):
    return ((hwnd == root or gui.IsChild(root, hwnd)) and gui.IsWindowVisible(hwnd)
            and gui.IsWindowEnabled(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid)


def _message(hwnd, msg, wp, lp):
    result = ct.c_size_t()
    if not _send(hwnd, msg, wp, lp, 0x22, 900, ct.byref(result)):
        raise OSError("目标控件没有响应或 Windows 拒绝了操作。")
    return result.value


def operate(name, args, choice):
    try:
        return _operate(name, args, choice)
    except pywintypes.error as exc:
        raise ValueError("窗口或控件已更换，或 Windows 拒绝了操作。") from exc


def _operate(name, args, choice):
    root, title = verified_window(choice)
    pid = choice["pid"]
    window_id = str(choice["stamp"])
    if name == "window_inspect":
        controls = []
        def visit(hwnd, _):
            if len(controls) < 80 and _child(root, hwnd, pid) and not _password(hwnd):
                left, top, right, bottom = gui.GetWindowRect(hwnd)
                center = gui.ScreenToClient(root, ((left + right) // 2, (top + bottom) // 2))
                controls.append({"id": str(hwnd), "class": gui.GetClassName(hwnd), "center": center,
                                 "text_input": bool(_edit(hwnd) and not gui.GetWindowLong(hwnd, con.GWL_STYLE) & con.ES_READONLY),
                                 "label": gui.GetWindowText(hwnd)[:100] if gui.GetClassName(hwnd) == "Button" else ""})
            return True
        gui.EnumChildWindows(root, visit, None)
        return json.dumps({"window_id": window_id, "title": title, "client": gui.GetClientRect(root),
                           "controls": controls}, ensure_ascii=False)
    if args.get("window_id") != window_id or gui.IsIconic(root):
        raise ValueError("请先检查当前已选窗口并使用回执中的 window_id。")
    if name == "window_type":
        hwnd = int(args["control"])
        value = args["text"]
        if (not _child(root, hwnd, pid) or not _edit(hwnd) or _password(hwnd)
                or gui.GetWindowLong(hwnd, con.GWL_STYLE) & con.ES_READONLY):
            raise ValueError("目标须为所选窗口内的普通可写文本框。")
        if not isinstance(value, str) or not 0 < len(value) <= 12000 or "\x00" in value:
            raise ValueError("请输入 1 至 12000 字的文本。")
        buffer = ct.create_unicode_buffer(value)
        verified_window(choice)
        _message(hwnd, con.EM_REPLACESEL, 1, ct.addressof(buffer))
        return "已向所选文本框的当前选区发送文本。"
    if name != "window_click":
        raise ValueError("未知窗口操作。")
    x, y = args["x"], args["y"]
    _, _, width, height = gui.GetClientRect(root)
    if type(x) is not int or type(y) is not int or not (0 <= x < width and 0 <= y < height):
        raise ValueError("点击位置超出窗口客户区。")
    screen = gui.ClientToScreen(root, (x, y))
    hwnd = gui.WindowFromPoint(screen)
    if not _child(root, hwnd, pid) or _password(hwnd):
        raise ValueError("该位置被遮挡或不属于所选窗口可操作区域。")
    cx, cy = gui.ScreenToClient(hwnd, screen)
    packed = (cx & 65535) | ((cy & 65535) << 16)
    verified_window(choice)
    _message(hwnd, con.WM_LBUTTONDOWN, con.MK_LBUTTON, packed)
    verified_window(choice)
    if not _child(root, hwnd, pid):
        raise ValueError("点击期间目标控件已改变。")
    _message(hwnd, con.WM_LBUTTONUP, 0, packed)
    return "已向所选窗口的目标位置发送单击。"
