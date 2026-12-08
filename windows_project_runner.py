"""Run a test in a capability-free Windows AppContainer and a single-process job."""
from __future__ import annotations

import ctypes as ct
from contextlib import closing
from ctypes import wintypes as wt
import msvcrt
import os
from pathlib import Path
import subprocess
import threading
import time
import uuid

import win32api
import win32job
import win32security
import pywintypes

from cancellation import raise_if_cancelled


class Startup(ct.Structure):
    _fields_ = [("cb", wt.DWORD), ("reserved", wt.LPWSTR), ("desktop", wt.LPWSTR),
                ("title", wt.LPWSTR), ("dimensions", wt.DWORD * 7), ("flags", wt.DWORD),
                ("show", wt.WORD), ("reserved_size", wt.WORD), ("reserved_bytes", ct.c_void_p),
                ("stdin", wt.HANDLE), ("stdout", wt.HANDLE), ("stderr", wt.HANDLE)]


class StartupEx(ct.Structure):
    _fields_ = [("base", Startup), ("attributes", ct.c_void_p)]


class ProcessInfo(ct.Structure):
    _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("pid", wt.DWORD), ("tid", wt.DWORD)]


class Capabilities(ct.Structure):
    _fields_ = [("sid", ct.c_void_p), ("capabilities", ct.c_void_p),
                ("count", wt.DWORD), ("reserved", wt.DWORD)]


def _grant(folder, sid, access):
    flags = win32security.DACL_SECURITY_INFORMATION
    sd = win32security.GetNamedSecurityInfo(str(folder), win32security.SE_FILE_OBJECT, flags)
    acl = sd.GetSecurityDescriptorDacl()
    acl.AddAccessAllowedAceEx(win32security.ACL_REVISION_DS, 3, access, sid)
    win32security.SetNamedSecurityInfo(str(folder), win32security.SE_FILE_OBJECT, flags, None, None, acl, None)


def _api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


def _checked(value, operation):
    if not value:
        code = ct.get_last_error()
        raise ct.WinError(code, f"{operation}: {ct.FormatError(code).strip()}")


def _child_environment(scratch):
    # AppContainer profile and temp data stay inside the disposable tree.
    windows = Path(os.environ["SystemRoot"])
    system = windows / "System32"
    values = {"SystemRoot": str(windows), "windir": str(windows), "SystemDrive": windows.drive,
              "ComSpec": str(system / "cmd.exe"), "PATH": str(system), "PATHEXT": ".COM;.EXE;.BAT;.CMD",
              "USERPROFILE": str(scratch), "APPDATA": str(scratch), "LOCALAPPDATA": str(scratch),
              "TEMP": str(scratch), "TMP": str(scratch)}
    return "\0".join(f"{name}={values[name]}" for name in sorted(values, key=str.casefold)) + "\0\0"


def run(runtime: Path, project: Path, script: Path, timeout=25):
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    envdll = ct.WinDLL("userenv", use_last_error=True)
    ptr, size = ct.c_void_p, ct.c_size_t
    profile_name = "Glossa.Test." + uuid.uuid4().hex
    create_profile = _api(envdll, "CreateAppContainerProfile", ct.c_long, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR,
                          ptr, wt.DWORD, ct.POINTER(ptr))
    delete_profile = _api(envdll, "DeleteAppContainerProfile", ct.c_long, wt.LPCWSTR)
    free_sid = _api(ct.WinDLL("advapi32"), "FreeSid", ptr, ptr)
    init = _api(kernel, "InitializeProcThreadAttributeList", wt.BOOL, ptr, wt.DWORD, wt.DWORD, ct.POINTER(size))
    update = _api(kernel, "UpdateProcThreadAttribute", wt.BOOL, ptr, wt.DWORD, size, ptr, size, ptr, ptr)
    delete = _api(kernel, "DeleteProcThreadAttributeList", None, ptr)
    create = _api(kernel, "CreateProcessW", wt.BOOL, wt.LPCWSTR, wt.LPWSTR, ptr, ptr, wt.BOOL,
                  wt.DWORD, ptr, wt.LPCWSTR, ct.POINTER(StartupEx), ct.POINTER(ProcessInfo))
    sid = ptr()
    # A nested AppContainer cannot create another independent AppContainer.
    query = _api(ct.WinDLL("advapi32", use_last_error=True), "GetTokenInformation", wt.BOOL,
                 wt.HANDLE, ct.c_int, ptr, wt.DWORD, ct.POINTER(wt.DWORD))
    with closing(win32security.OpenProcessToken(win32api.GetCurrentProcess(), 8)) as token:
        needed = wt.DWORD()
        nested = wt.DWORD()
        _checked(query(int(token), 29, ct.byref(nested), ct.sizeof(nested), ct.byref(needed)),
                 "GetTokenInformation(TokenIsAppContainer)")
        if nested.value:
            raise OSError("当前宿主已处于 Windows AppContainer，无法启动独立测试容器。")
        hr = create_profile(profile_name, "Glossa project test", "Disposable project test", None, 0, ct.byref(sid))
    if hr < 0:
        raise OSError(f"CreateAppContainerProfile: HRESULT 0x{hr & 0xffffffff:08x}")
    try:
        sid_len = _api(ct.WinDLL("advapi32"), "GetLengthSid", wt.DWORD, ptr)(sid)
        trustee = pywintypes.SID(ct.string_at(sid, sid_len))
        _grant(runtime, trustee, 0x1200A9)   # File generic read and execute
        scratch = runtime.parent / "scratch"
        scratch.mkdir()
        label = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "S:(ML;OICI;NW;;;LW)", win32security.SDDL_REVISION_1)
        for folder in (project, scratch):
            _grant(folder, trustee, 0x1301BF)
            win32security.SetNamedSecurityInfo(str(folder), win32security.SE_FILE_OBJECT,
                                               win32security.LABEL_SECURITY_INFORMATION, None, None, None,
                                               label.GetSecurityDescriptorSacl())
        caps = Capabilities(sid, None, 0, 0)
        length = size()
        init(None, 3, 0, ct.byref(length))
        attrs = ct.create_string_buffer(length.value)
        _checked(init(attrs, 3, 0, ct.byref(length)), "InitializeProcThreadAttributeList")
        try:
            with closing(win32job.CreateJobObject(None, uuid.uuid4().hex)) as job, open(os.devnull, "rb") as nul:
                limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
                limits["BasicLimitInformation"].update(
                    LimitFlags=(win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS | win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                                | win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY), ActiveProcessLimit=1)
                limits["ProcessMemoryLimit"] = 384 * 1024 * 1024
                win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
                rfd, wfd = os.pipe()
                with os.fdopen(rfd, "rb", buffering=0) as reader, os.fdopen(wfd, "wb", buffering=0) as writer:
                    handles = (wt.HANDLE * 2)(msvcrt.get_osfhandle(nul.fileno()), msvcrt.get_osfhandle(wfd))
                    for handle in handles:
                        os.set_handle_inheritable(handle, True)
                    jobs = (wt.HANDLE * 1)(int(job))
                    # The job is attached atomically before any project instruction can run.
                    for key, value in ((0x20009, caps), (0x20002, handles), (0x2000D, jobs)):
                        _checked(update(attrs, 0, key, ct.byref(value), ct.sizeof(value), None, None),
                                 f"UpdateProcThreadAttribute({key:#x})")
                    si = StartupEx()
                    si.base.cb = ct.sizeof(si)
                    si.base.flags = 0x100  # STARTF_USESTDHANDLES
                    si.base.stdin, si.base.stdout, si.base.stderr = handles[0], handles[1], handles[1]
                    si.attributes = ct.addressof(attrs)
                    if script == runtime / "check.cjs":
                        exe = str(runtime / "node.exe")
                        flags = ["--max-old-space-size=96", "--v8-pool-size=1"]
                    else:
                        exe = str(runtime / "python.exe")
                        flags = ["-I", "-B", "-u"]
                    cmd = ct.create_unicode_buffer(subprocess.list2cmdline([exe, *flags, str(script)]))
                    env = ct.create_unicode_buffer(_child_environment(scratch))
                    pi = ProcessInfo()
                    _checked(create(exe, cmd, None, None, True, 0x08080400, env, str(project),
                                    ct.byref(si), ct.byref(pi)), "CreateProcessW")
                    win32api.CloseHandle(pi.thread)
                    try:
                        writer.close()
                        tail = bytearray()
                        def drain():
                            while chunk := reader.read(8192):
                                tail.extend(chunk)
                                del tail[:-8192]
                        thread = threading.Thread(target=drain, daemon=True)
                        thread.start()
                        import win32event
                        deadline = time.monotonic() + timeout
                        try:
                            while win32event.WaitForSingleObject(pi.process, 100) == win32event.WAIT_TIMEOUT:
                                raise_if_cancelled("workspace_test")
                                if time.monotonic() >= deadline:
                                    raise TimeoutError("测试超过时限。")
                        finally:
                            if win32event.WaitForSingleObject(pi.process, 0) == win32event.WAIT_TIMEOUT:
                                win32job.TerminateJobObject(job, 1)
                            thread.join()
                        import win32process
                        return win32process.GetExitCodeProcess(pi.process), tail.decode("utf-8", "replace")
                    finally:
                        win32api.CloseHandle(pi.process)
        finally:
            delete(attrs)
    except pywintypes.error as exc:
        raise OSError(str(exc)) from exc
    finally:
        free_sid(sid)
        delete_profile(profile_name)
