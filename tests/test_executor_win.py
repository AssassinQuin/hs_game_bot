"""win:结构体布局、窗口筛选纯函数、只读系统查询(不发送任何输入)、执行层的两条结构性约束。"""
import ast
import ctypes
import sys
from pathlib import Path

import pytest

from hsbot.executor.coords import Rect
from hsbot.executor.win import INPUT, MOUSEINPUT, GameWindowCriteria, WindowInfo, select_game_window

win32_only = pytest.mark.skipif(sys.platform != "win32", reason="执行层只支持 Windows")


def win(hwnd=1, cls="UnityWndClass", proc="Hearthstone.exe", title="Hearthstone", w=2560, h=1440,
        minimized=False):
    return WindowInfo(hwnd=hwnd, title=title, cls=cls, pid=100 + hwnd, proc_name=proc,
                      client=Rect(0, 0, w, h), is_foreground=False, is_minimized=minimized)


@win32_only
def test_input_struct_layout_matches_platform():
    ptr = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(INPUT) == (40 if ptr == 8 else 28)
    assert ctypes.sizeof(MOUSEINPUT) == (32 if ptr == 8 else 24)
    assert INPUT.mi.offset == ptr            # type 之后是联合体(含对齐填充)


def test_select_prefers_process_name_over_class():
    other = win(hwnd=1, proc="OtherUnityGame.exe", title="Other")
    game = win(hwnd=2, cls="SomeClass", proc="hearthstone.exe")     # 进程名不分大小写
    assert select_game_window([other, game]) is game


def test_select_rejects_other_unity_game_with_known_process():
    assert select_game_window([win(hwnd=1, proc="OtherUnityGame.exe")]) is None


def test_select_falls_back_to_class_only_when_process_unknown():
    unknown = win(hwnd=1, proc="")           # 进程名拿不到(权限等):才看窗口类
    assert select_game_window([unknown]) is unknown


def test_select_takes_largest_client_when_multiple():
    small, big = win(hwnd=1, w=1280, h=720), win(hwnd=2)
    assert select_game_window([small, big]) is big


def test_select_ignores_minimized_windows():
    minimized = win(hwnd=1, minimized=True)
    restored = win(hwnd=2, w=1280, h=720)
    assert select_game_window([minimized, restored]) is restored
    assert select_game_window([minimized]) is None


def test_select_returns_none_without_match():
    chrome = win(hwnd=1, cls="Chrome_WidgetWin_1", proc="chrome.exe")
    assert select_game_window([chrome]) is None
    assert select_game_window([]) is None


@win32_only
def test_live_queries_are_read_only_and_sane():
    from hsbot.executor.win import WinApi
    api = WinApi()
    vs = api.virtual_screen()
    assert vs.width > 0 and vs.height > 0
    assert api.dpi_awareness() in (-1, 0, 1, 2)
    assert api.monitor_count() >= 1
    assert isinstance(api.foreground(), int) and api.foreground() >= 0
    pos = api.cursor_pos()
    assert pos is None or (isinstance(pos, tuple) and len(pos) == 2)
    assert api.client_rect(0) is None         # 无效句柄:查不到,不崩


@win32_only
def test_windows_refuse_to_report_logical_coordinates():
    # 进程不感知 DPI 时窗口矩形是逻辑像素(本机 2048×1152),与"坐标一律物理像素"冲突
    from hsbot.executor.win import ExecutorUnavailable, WinApi
    api = WinApi()
    if api.dpi_awareness() >= 1:
        pytest.skip("测试进程已是 DPI 感知,无法验证拒绝路径")
    with pytest.raises(ExecutorUnavailable, match="DPI"):
        api.windows()


@win32_only
def test_enum_callback_does_not_swallow_base_exceptions(monkeypatch):
    # ctypes 回调会吞掉异常:窗口枚举必须把回调里的异常(含 KeyboardInterrupt)带给调用者
    from hsbot.executor.win import WinApi
    api = WinApi()
    monkeypatch.setattr(WinApi, "dpi_awareness", lambda self: 2)   # 只谎报感知级别,不真的改进程

    def boom(self, hwnd):
        raise KeyboardInterrupt

    monkeypatch.setattr(WinApi, "_window_info", boom)
    with pytest.raises(KeyboardInterrupt):
        api.windows()


@win32_only
def test_guard_against_real_injection_is_installed():
    from hsbot.executor.win import WinApi
    # 先做结构性断言:确认真实方法已被替换,再做行为验证(此时不可能碰到真实 API)
    assert WinApi.send_mouse.__qualname__ == "_forbidden_send_mouse"
    assert WinApi.enable_dpi_awareness.__qualname__ == "_forbidden_enable_dpi"
    with pytest.raises(AssertionError, match="测试禁止真实鼠标注入"):
        WinApi().send_mouse(0, 0, 0)
    with pytest.raises(AssertionError, match="测试禁止置位进程 DPI 感知"):
        WinApi().enable_dpi_awareness()


def test_executor_does_not_import_other_hsbot_modules():
    # 分层约束(spec §3):执行层不 import hsbot 其他模块,只允许包内相对导入
    offenders = []
    for path in sorted((Path(__file__).resolve().parents[1] / "hsbot" / "executor").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            offenders += [f"{path.name}:{node.lineno} -> {name}" for name in names
                          if name == "hsbot" or name.startswith("hsbot.")]
    assert offenders == []


def test_send_input_is_reachable_only_through_the_gate():
    # spec §6 的结构性约束,用 AST 检查而不是靠注释:
    # ① 全包只有 backend 的 _send 与 release_now 调用 send_mouse;② 只有 send_mouse 调用 SendInput
    pkg = Path(__file__).resolve().parents[1] / "hsbot" / "executor"
    callers, send_input_users = [], []
    for path in sorted(pkg.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
            for node in ast.walk(func):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                if name == "send_mouse" and func.name != "send_mouse":
                    callers.append(f"{path.name}:{func.name}")
                if name == "SendInput":
                    send_input_users.append(f"{path.name}:{func.name}")
    assert sorted(callers) == ["backend.py:_send", "backend.py:release_now"]
    assert send_input_users == ["win.py:send_mouse"]
