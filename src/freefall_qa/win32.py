"""Windows process, ownership-tracked cleanup, window discovery, env sanitizer, and PostMessage helpers."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

HWND_BOTTOM = 1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SW_SHOWNOACTIVATE = 4

WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002

PROCESS_SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x00001000
WAIT_TIMEOUT = 0x00000102
CWP_SKIPINVISIBLE = 0x0001
CWP_SKIPDISABLED = 0x0002
CWP_SKIPTRANSPARENT = 0x0004

SECRET_ENV_SUFFIXES = (
    "_API_KEY",
    "_KEY",
    "_TOKEN",
    "_SECRET",
    "_PASSWORD",
    "_PASS",
    "_PASSWD",
    "_CREDENTIAL",
    "_CREDENTIALS",
    "_AUTH",
    "_COOKIE",
    "_PAT",
    "_DSN",
    "_CONNECTION_STRING",
)
SECRET_ENV_NAMES = frozenset(
    {
        "TOKEN",
        "SECRET",
        "PASSWORD",
        "PASSWD",
        "DATABASE_URL",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "UV_INDEX_URL",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GOOGLE_APPLICATION_CREDENTIALS",
    }
)

_MODIFIER_VKS = frozenset({0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5})


def sanitized_child_env(
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Strip secret-bearing environment variables before spawning child target processes."""
    source = os.environ if env is None else env
    cleaned = {
        k: v
        for k, v in source.items()
        if k.upper() not in SECRET_ENV_NAMES and not k.upper().endswith(SECRET_ENV_SUFFIXES)
    }
    if overrides:
        cleaned.update(overrides)
    return cleaned


def _configure_kernel32(k32):
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    k32.WaitForSingleObject.restype = wt.DWORD
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    k32.GetProcessTimes.argtypes = [
        wt.HANDLE,
        ctypes.POINTER(wt.FILETIME),
        ctypes.POINTER(wt.FILETIME),
        ctypes.POINTER(wt.FILETIME),
        ctypes.POINTER(wt.FILETIME),
    ]
    k32.GetProcessTimes.restype = wt.BOOL
    k32.GetCurrentThreadId.argtypes = []
    k32.GetCurrentThreadId.restype = wt.DWORD
    k32.ProcessIdToSessionId.argtypes = [wt.DWORD, ctypes.POINTER(wt.DWORD)]
    k32.ProcessIdToSessionId.restype = wt.BOOL
    return k32


def _configure_user32(u32):
    u32.IsWindow.argtypes = [wt.HWND]
    u32.IsWindow.restype = wt.BOOL
    u32.IsWindowVisible.argtypes = [wt.HWND]
    u32.IsWindowVisible.restype = wt.BOOL
    u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u32.GetWindowThreadProcessId.restype = wt.DWORD
    u32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u32.GetClientRect.restype = wt.BOOL
    u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u32.GetWindowRect.restype = wt.BOOL
    u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u32.GetClassNameW.restype = ctypes.c_int
    u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u32.GetWindowTextW.restype = ctypes.c_int
    u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    u32.SetWindowPos.restype = wt.BOOL
    u32.PostMessageA.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u32.PostMessageA.restype = wt.BOOL
    u32.ChildWindowFromPointEx.argtypes = [wt.HWND, wt.POINT, wt.UINT]
    u32.ChildWindowFromPointEx.restype = wt.HWND
    u32.MapWindowPoints.argtypes = [wt.HWND, wt.HWND, ctypes.POINTER(wt.POINT), wt.UINT]
    u32.MapWindowPoints.restype = ctypes.c_int
    u32.GetProcessWindowStation.argtypes = []
    u32.GetProcessWindowStation.restype = wt.HANDLE
    u32.GetThreadDesktop.argtypes = [wt.DWORD]
    u32.GetThreadDesktop.restype = wt.HANDLE
    u32.GetUserObjectInformationW.argtypes = [
        wt.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
    ]
    u32.GetUserObjectInformationW.restype = wt.BOOL
    return u32


def list_pids_by_name(exe_name: str) -> list[int]:
    """Return sorted PIDs matching basename of `exe_name` via tasklist."""
    name = Path(str(exe_name or "").strip()).name
    if not name or os.name != "nt":
        return []
    pids: list[int] = []
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
            text=True,
            encoding="mbcs",
            errors="replace",
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        lower_name = name.lower()
        for line in out.splitlines():
            line = line.strip()
            if not line or line.startswith("INFO:"):
                continue
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == lower_name:
                try:
                    pids.append(int(parts[1]))
                except ValueError:
                    pass
    except Exception:
        pass
    return sorted(pids)


def get_process_creation_time(pid: int) -> int | None:
    """Return the Windows FILETIME creation timestamp for `pid`, or None if unavailable."""
    if os.name != "nt" or not pid or pid <= 0:
        return None
    try:
        k32 = _configure_kernel32(ctypes.WinDLL("kernel32", use_last_error=True))
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        try:
            creation = wt.FILETIME()
            exit_t = wt.FILETIME()
            kernel_t = wt.FILETIME()
            user_t = wt.FILETIME()
            if not k32.GetProcessTimes(
                h,
                ctypes.byref(creation),
                ctypes.byref(exit_t),
                ctypes.byref(kernel_t),
                ctypes.byref(user_t),
            ):
                return None
            return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        finally:
            k32.CloseHandle(h)
    except Exception:
        return None


def kill_pids(pids: list[int]) -> list[int]:
    """Force-terminate explicitly owned PIDs via taskkill and return those attempted."""
    killed: list[int] = []
    if os.name != "nt":
        return killed
    for pid in pids:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                check=False,
                timeout=10,
            )
            killed.append(int(pid))
        except Exception:
            pass
    return killed


def kill_owned_pids(owned: Mapping[int, int | None]) -> list[int]:
    """Terminate only tracked PIDs whose creation timestamp still matches to prevent PID-reuse kills."""
    if os.name != "nt" or not owned:
        return []
    targets: list[int] = []
    for raw_pid, expected_ctime in owned.items():
        pid = int(raw_pid)
        if pid <= 0 or not is_pid_alive(pid):
            continue
        if expected_ctime is not None:
            actual_ctime = get_process_creation_time(pid)
            if actual_ctime is None or actual_ctime != expected_ctime:
                continue
        targets.append(pid)
    return kill_pids(sorted(set(targets)))


def is_pid_alive(pid: int | None, hwnd: int | None = None) -> bool:
    if os.name != "nt":
        return False
    if pid is not None and pid > 0:
        try:
            k32 = _configure_kernel32(ctypes.WinDLL("kernel32", use_last_error=True))
            h = k32.OpenProcess(PROCESS_SYNCHRONIZE, False, int(pid))
            if h:
                try:
                    return int(k32.WaitForSingleObject(h, 0)) == WAIT_TIMEOUT
                finally:
                    k32.CloseHandle(h)
            return False
        except Exception:
            pass
    if hwnd:
        try:
            u32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
            return bool(u32.IsWindow(wt.HWND(hwnd)))
        except Exception:
            pass
    return False


def find_target_window(
    target_pids: set[int],
    min_width: int = 320,
    min_height: int = 240,
) -> dict | None:
    """Find the largest visible top-level window belonging to `target_pids`."""
    if os.name != "nt" or not target_pids:
        return None
    found: list[dict] = []
    u32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
    wnd_enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def enum_cb(hwnd, _):
        try:
            if not u32.IsWindowVisible(hwnd):
                return 1
            pid = wt.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value not in target_pids:
                return 1
            rect = wt.RECT()
            if not u32.GetClientRect(hwnd, ctypes.byref(rect)):
                return 1
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w >= min_width and h >= min_height:
                wrect = wt.RECT()
                u32.GetWindowRect(hwnd, ctypes.byref(wrect))
                cls_buf = ctypes.create_unicode_buffer(256)
                u32.GetClassNameW(hwnd, cls_buf, 256)
                title_buf = ctypes.create_unicode_buffer(512)
                u32.GetWindowTextW(hwnd, title_buf, 512)
                found.append(
                    {
                        "hwnd": int(hwnd),
                        "pid": int(pid.value),
                        "class": cls_buf.value,
                        "title": title_buf.value,
                        "client_size": [w, h],
                        "window_rect": [wrect.left, wrect.top, wrect.right, wrect.bottom],
                    }
                )
        except Exception:
            pass
        return 1

    cb = wnd_enum_proc(enum_cb)
    u32.EnumWindows.argtypes = [wnd_enum_proc, wt.LPARAM]
    u32.EnumWindows.restype = wt.BOOL
    ctypes.set_last_error(0)
    ok = u32.EnumWindows(cb, 0)
    err = ctypes.get_last_error()
    # Empty/isolated desktops return FALSE with last_error=0; treat only non-zero Win32 error as fatal.
    if not ok and err != 0:
        raise RuntimeError(f"ERR_FFQA_ENUMWINDOWS: err={err}")
    if not found:
        return None
    found.sort(key=lambda d: d["client_size"][0] * d["client_size"][1], reverse=True)
    return found[0]


def send_window_to_bottom(hwnd: int) -> None:
    if os.name != "nt":
        return
    u32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
    u32.SetWindowPos(
        wt.HWND(hwnd),
        wt.HWND(HWND_BOTTOM),
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )


def post_window_close(hwnd: int) -> None:
    if os.name != "nt":
        return
    u32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
    u32.PostMessageA(wt.HWND(hwnd), WM_CLOSE, 0, 0)


def _scale_and_target_child(
    u32,
    hwnd: int,
    x: int,
    y: int,
    logical_size: tuple[int, int] | None,
) -> tuple[int, int, int]:
    """Scale logical coordinates to client pixels and resolve a nested child control HWND if present."""
    px, py = int(x), int(y)
    if logical_size is not None and logical_size[0] > 0 and logical_size[1] > 0:
        crect = wt.RECT()
        if u32.GetClientRect(wt.HWND(hwnd), ctypes.byref(crect)):
            cw = crect.right - crect.left
            ch = crect.bottom - crect.top
            if cw > 0 and ch > 0:
                px = round(px * (cw / float(logical_size[0])))
                py = round(py * (ch / float(logical_size[1])))

    target_hwnd = int(hwnd)
    pt = wt.POINT(px, py)
    for _ in range(4):
        child = u32.ChildWindowFromPointEx(
            wt.HWND(target_hwnd),
            pt,
            CWP_SKIPINVISIBLE | CWP_SKIPDISABLED | CWP_SKIPTRANSPARENT,
        )
        child_int = int(child) if child else 0
        if not child_int or child_int == target_hwnd:
            break
        u32.MapWindowPoints(wt.HWND(target_hwnd), wt.HWND(child_int), ctypes.byref(pt), 1)
        target_hwnd = child_int
    return target_hwnd, int(pt.x), int(pt.y)


def post_mouse_move(
    hwnd: int,
    x: int,
    y: int,
    logical_size: tuple[int, int] | None = None,
) -> dict:
    """Fallback mouse move via Win32 PostMessageA when Frida is disabled."""
    if os.name != "nt" or not hwnd:
        return {"ok": False, "error": "ERR_FFQA_WIN32_UNAVAILABLE"}
    u32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
    target_hwnd, px, py = _scale_and_target_child(u32, int(hwnd), int(x), int(y), logical_size)
    lparam = (((py & 0xFFFF) << 16) | (px & 0xFFFF)) & 0xFFFFFFFF
    ok = bool(u32.PostMessageA(wt.HWND(target_hwnd), WM_MOUSEMOVE, 0, lparam))
    return {"ok": ok, "route": "win32_postmessage", "hwnd": target_hwnd, "x": px, "y": py}


def post_mouse_click(
    hwnd: int,
    x: int,
    y: int,
    button: str = "left",
    hold_ms: int = 35,
    logical_size: tuple[int, int] | None = None,
) -> dict:
    """Fallback mouse click via Win32 PostMessageA when Frida is disabled."""
    if os.name != "nt" or not hwnd:
        return {"ok": False, "error": "ERR_FFQA_WIN32_UNAVAILABLE"}
    is_right = str(button or "left").lower() == "right"
    down_msg = WM_RBUTTONDOWN if is_right else WM_LBUTTONDOWN
    up_msg = WM_RBUTTONUP if is_right else WM_LBUTTONUP
    wparam = MK_RBUTTON if is_right else MK_LBUTTON
    hold = max(15, min(500, int(hold_ms))) / 1000.0
    u32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
    target_hwnd, px, py = _scale_and_target_child(u32, int(hwnd), int(x), int(y), logical_size)
    lparam = (((py & 0xFFFF) << 16) | (px & 0xFFFF)) & 0xFFFFFFFF
    u32.PostMessageA(wt.HWND(target_hwnd), WM_MOUSEMOVE, 0, lparam)
    ok_down = bool(u32.PostMessageA(wt.HWND(target_hwnd), down_msg, wparam, lparam))
    time.sleep(hold)
    ok_up = bool(u32.PostMessageA(wt.HWND(target_hwnd), up_msg, 0, lparam))
    return {
        "ok": ok_down and ok_up,
        "route": "win32_postmessage",
        "hwnd": target_hwnd,
        "x": px,
        "y": py,
        "button": "right" if is_right else "left",
    }


def post_key_press(hwnd: int, vk: int | Sequence[int], hold_ms: int = 120) -> dict:
    """Fallback key press (single VK or modifier combo) via Win32 PostMessageA."""
    if os.name != "nt" or not hwnd:
        return {"ok": False, "error": "ERR_FFQA_WIN32_UNAVAILABLE"}
    raw_vks = [int(v) & 0xFF for v in vk] if isinstance(vk, Sequence) and not isinstance(vk, (str, bytes)) else [int(vk) & 0xFF]
    if not raw_vks:
        return {"ok": False, "error": "ERR_FFQA_WIN32_EMPTY_VK"}
    mods: list[int] = []
    mains: list[int] = []
    for code in raw_vks:
        if code in _MODIFIER_VKS:
            if code not in mods:
                mods.append(code)
        elif code not in mains:
            mains.append(code)
    ordered = mods + mains
    hold = max(30, min(1000, int(hold_ms))) / 1000.0
    u32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
    ok = True
    for code in ordered:
        if not u32.PostMessageA(wt.HWND(hwnd), WM_KEYDOWN, code, 1):
            ok = False
    time.sleep(hold)
    for code in reversed(ordered):
        if not u32.PostMessageA(wt.HWND(hwnd), WM_KEYUP, code, 0xC0000001):
            ok = False
    return {"ok": ok, "route": "win32_postmessage", "vks": ordered, "hold_ms": int(hold_ms)}


def record_desktop_context(out_path: Path) -> dict | None:
    """Persist non-secret Win32 window-station and desktop diagnostic info."""
    if os.name != "nt":
        return None
    try:
        u32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
        k32 = _configure_kernel32(ctypes.WinDLL("kernel32", use_last_error=True))

        def obj_name(handle: int | None) -> str | None:
            if not handle:
                return None
            buf = ctypes.create_unicode_buffer(256)
            needed = wt.DWORD(0)
            ok = u32.GetUserObjectInformationW(
                wt.HANDLE(handle), 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)
            )
            return buf.value if ok else None

        winsta = u32.GetProcessWindowStation()
        desk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
        sid = wt.DWORD(0)
        k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid))
        info = {
            "pid": os.getpid(),
            "session_id": int(sid.value),
            "winsta": obj_name(winsta),
            "desktop": obj_name(desk),
            "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(info, indent=2), encoding="utf-8")
        return info
    except Exception:
        return None
