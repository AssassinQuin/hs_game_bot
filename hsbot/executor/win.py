"""Win32 封装(ctypes)—— 执行层唯一碰 user32 / kernel32 / shcore 的模块。

为什么用 ctypes:pywin32 在本机 DLL 加载失败(2026-11-27 实测),pydirectinput 未装;
与调研 §1.1 结论一致("直写 SendInput,首选,零依赖")。
本模块只做系统调用的忠实转述:不做安全判断(安全闸在 backend.py),不解释游戏语义。
唯一的例外是 windows():进程不感知 DPI 时它报出的是逻辑像素,与"坐标一律物理像素"冲突,
所以直接拒绝,而不是悄悄给出会点偏的数。
64 位下句柄与结构体布局是这类代码最高频的故障源,所以每个调用都显式声明 argtypes / restype。
非 Windows 平台 import 不报错,但 WinApi() 构造会抛 ExecutorUnavailable。
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass

from .coords import Rect

# ── WinUser.h / WinNT.h 常量 ──
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
INPUT_MOUSE = 0
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
SM_CMONITORS = 80
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_PER_MONITOR_DPI_AWARE = 2
VK_F12 = 0x7B                      # 急停键默认值(依据见 spec §7)


class ExecutorUnavailable(RuntimeError):
    """无法使用真实系统 API(非 Windows、DPI 感知未置位、游戏窗口不可用)。"""


class MOUSEINPUT(ctypes.Structure):
    _fields_ = (("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t))


class KEYBDINPUT(ctypes.Structure):
    _fields_ = (("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t))


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = (("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD))


class _INPUTUNION(ctypes.Union):
    _fields_ = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT))


class INPUT(ctypes.Structure):
    """winnt.h 的 INPUT:type + 匿名联合。布局须与系统一致(64 位下 40 字节)。"""

    _fields_ = (("type", wintypes.DWORD), ("u", _INPUTUNION))
    _anonymous_ = ("u",)


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    cls: str
    pid: int
    proc_name: str             # 取不到时为空串(权限等)
    client: Rect               # 客户区在屏幕上的矩形;物理像素,须进程已 DPI 感知
    is_foreground: bool
    is_minimized: bool         # 最小化的窗口矩形在屏幕外(-32000),不能当点击目标


@dataclass(frozen=True)
class GameWindowCriteria:
    """判据:进程名为主;进程名拿不到时才看窗口类前缀。"""

    proc_name: str = "Hearthstone.exe"
    cls_prefix: str = "Unity"


def select_game_window(windows, criteria: GameWindowCriteria = GameWindowCriteria()):
    """从可见顶层窗口里挑炉石窗口;多个命中取客户区最大的;没有则 None。

    进程名已知且不是炉石的 Unity 窗口一律排除 —— 否则同时开着别的 Unity 游戏会误认。"""
    def rank(w: WindowInfo) -> tuple[int, int]:
        if w.is_minimized:
            return (0, 0)
        by_proc = w.proc_name.lower() == criteria.proc_name.lower()
        by_cls = not w.proc_name and w.cls.startswith(criteria.cls_prefix)
        return (2 if by_proc else 1 if by_cls else 0, w.client.width * w.client.height)

    best = max(windows, key=rank, default=None)
    return best if best is not None and rank(best)[0] else None


class WinApi:
    """真实的 Win32 调用。只在 Windows 可构造。"""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ExecutorUnavailable("执行层只支持 Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._bind()

    # ---------- 查询 ----------
    def virtual_screen(self) -> Rect:
        u = self._user32
        return Rect(u.GetSystemMetrics(SM_XVIRTUALSCREEN), u.GetSystemMetrics(SM_YVIRTUALSCREEN),
                    u.GetSystemMetrics(SM_CXVIRTUALSCREEN), u.GetSystemMetrics(SM_CYVIRTUALSCREEN))

    def monitor_count(self) -> int:
        return self._user32.GetSystemMetrics(SM_CMONITORS)

    def dpi_awareness(self) -> int:
        """0 不感知 / 1 系统级 / 2 每显示器;查不到返回 -1。"""
        try:
            shcore = ctypes.WinDLL("shcore")
        except OSError:
            return -1
        shcore.GetProcessDpiAwareness.argtypes = (wintypes.HANDLE, ctypes.POINTER(ctypes.c_int))
        shcore.GetProcessDpiAwareness.restype = ctypes.c_long
        value = ctypes.c_int(-1)
        if shcore.GetProcessDpiAwareness(None, ctypes.byref(value)) != 0:
            return -1
        return value.value

    def enable_dpi_awareness(self) -> bool:
        """置位每显示器 DPI 感知。已经置位过(或系统不支持)时返回 False,不算错误。"""
        u = self._user32
        if hasattr(u, "SetProcessDpiAwarenessContext"):
            if u.SetProcessDpiAwarenessContext(wintypes.HANDLE(-4)):    # PER_MONITOR_AWARE_V2
                return True
        try:
            shcore = ctypes.WinDLL("shcore")
        except OSError:
            return False
        shcore.SetProcessDpiAwareness.argtypes = (ctypes.c_int,)
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        return shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE) == 0

    def client_rect(self, hwnd: int) -> Rect | None:
        """窗口客户区在屏幕上的矩形(物理像素);窗口已不存在时返回 None。"""
        u = self._user32
        rect = wintypes.RECT()
        origin = wintypes.POINT(0, 0)
        if not u.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        if not u.ClientToScreen(hwnd, ctypes.byref(origin)):
            return None
        return Rect(origin.x, origin.y, rect.right - rect.left, rect.bottom - rect.top)

    def windows(self) -> list[WindowInfo]:
        """可见顶层窗口。进程不感知 DPI 时拒绝返回:那时的矩形是逻辑像素,会点偏。"""
        if self.dpi_awareness() < 1:
            raise ExecutorUnavailable(
                "进程不是 DPI 感知:窗口矩形会是逻辑像素;先调用 enable_dpi_awareness()")
        u = self._user32
        out: list[WindowInfo] = []
        errors: list[BaseException] = []

        def visit(hwnd, _lparam):
            try:
                if u.IsWindowVisible(hwnd):
                    out.append(self._window_info(hwnd))
            except BaseException as exc:  # noqa: BLE001  ctypes 回调会吞掉异常,必须自己带出去
                errors.append(exc)
                return False
            return True

        u.EnumWindows(self._WNDENUMPROC(visit), 0)
        if errors:
            raise errors[0]
        return out

    def _window_info(self, hwnd) -> WindowInfo:
        u = self._user32
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, buf, 256)
        title = buf.value
        u.GetClassNameW(hwnd, buf, 256)
        cls = buf.value
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        client = self.client_rect(hwnd)
        fg = u.GetForegroundWindow()
        return WindowInfo(hwnd=int(hwnd), title=title, cls=cls, pid=int(pid.value),
                          proc_name=self._proc_name(int(pid.value)),
                          client=client if client is not None else Rect(0, 0, 0, 0),
                          is_foreground=fg is not None and fg == hwnd,
                          is_minimized=bool(u.IsIconic(hwnd)))

    def _proc_name(self, pid: int) -> str:
        k = self._kernel32
        handle = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return os.path.basename(buf.value)
        finally:
            k.CloseHandle(handle)

    def foreground(self) -> int:
        fg = self._user32.GetForegroundWindow()
        return int(fg) if fg else 0

    def cursor_pos(self) -> tuple[int, int] | None:
        pt = wintypes.POINT()
        if not self._user32.GetCursorPos(ctypes.byref(pt)):
            return None
        return pt.x, pt.y

    def key_pressed(self, vk: int) -> bool:
        """正被按住(高位)或自上次查询以来被按过(低位)都算:
        一次很短的点按可能恰好落在两次查询之间,只看高位会漏掉。"""
        state = self._user32.GetAsyncKeyState(vk)
        return bool(state & 0x8000 or state & 1)

    # ---------- 发送 ----------
    def send_mouse(self, nx: int, ny: int, flags: int) -> bool:
        """SendInput 一条鼠标事件;坐标为 0..65535 归一化(换算归 coords)。
        执行层里只有 backend 的 _send 与 release_now 会调用它(受 AST 测试约束,
        见 tests/test_executor_win.py::test_send_input_is_reachable_only_through_the_gate):
        _send 在安全闸之后,release_now 只松不按。"""
        inp = INPUT(type=INPUT_MOUSE)
        inp.mi = MOUSEINPUT(dx=nx, dy=ny, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
        return self._user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) == 1

    # ---------- 绑定 ----------
    def _bind(self) -> None:
        u, k = self._user32, self._kernel32
        self._WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.argtypes = (self._WNDENUMPROC, wintypes.LPARAM)
        u.EnumWindows.restype = wintypes.BOOL
        u.IsWindowVisible.argtypes = (wintypes.HWND,)
        u.IsWindowVisible.restype = wintypes.BOOL
        u.IsIconic.argtypes = (wintypes.HWND,)
        u.IsIconic.restype = wintypes.BOOL
        u.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        u.GetClientRect.restype = wintypes.BOOL
        u.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        u.ClientToScreen.restype = wintypes.BOOL
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        u.GetCursorPos.restype = wintypes.BOOL
        u.GetSystemMetrics.argtypes = (ctypes.c_int,)
        u.GetSystemMetrics.restype = ctypes.c_int
        u.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        u.GetAsyncKeyState.restype = ctypes.c_short
        u.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        u.SendInput.restype = wintypes.UINT
        if hasattr(u, "SetProcessDpiAwarenessContext"):
            u.SetProcessDpiAwarenessContext.argtypes = (wintypes.HANDLE,)
            u.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD))
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        k.CloseHandle.restype = wintypes.BOOL
