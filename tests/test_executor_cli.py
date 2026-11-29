"""cli:python -m hsbot.executor probe —— 只读诊断,不发送任何输入。"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hsbot.executor.__main__ import main, probe
from hsbot.executor.coords import Rect
from hsbot.executor.win import ExecutorUnavailable, WindowInfo

win32_only = pytest.mark.skipif(sys.platform != "win32", reason="执行层只支持 Windows")


class FakeApi:
    def __init__(self, windows=()):
        self._windows = list(windows)
        self.sent = []
        self.dpi = 0

    def dpi_awareness(self):
        return self.dpi

    def enable_dpi_awareness(self):
        self.dpi = 2
        return True

    def virtual_screen(self):
        return Rect(0, 0, 2560, 1440)

    def windows(self):
        return list(self._windows)

    def send_mouse(self, nx, ny, flags):
        self.sent.append((nx, ny, flags))
        return True


def lines():
    out = []
    return out, out.append


def test_probe_reports_not_found_and_sends_nothing():
    api = FakeApi()
    out, emit = lines()
    assert probe(api, emit) == 3
    assert any("未找到炉石窗口" in line for line in out)
    assert api.sent == []


def test_probe_reports_game_window_rect():
    game = WindowInfo(hwnd=99, title="Hearthstone", cls="UnityWndClass", pid=4,
                      proc_name="Hearthstone.exe", client=Rect(8, 30, 2560, 1440),
                      is_foreground=True, is_minimized=False)
    api = FakeApi(windows=[game])
    out, emit = lines()
    assert probe(api, emit) == 0
    assert any("left=8 top=30 2560x1440" in line for line in out)
    assert api.sent == []


def test_probe_reports_error_when_real_api_is_unavailable(monkeypatch):
    import hsbot.executor.win as win_module

    def boom():
        raise ExecutorUnavailable("执行层只支持 Windows")

    monkeypatch.setattr(win_module, "WinApi", boom)
    assert probe() == 1


def test_main_without_subcommand_shows_usage(capsys):
    assert main([]) == 2
    assert "probe" in capsys.readouterr().err            # 用法说明要指明有哪些子命令


@win32_only
def test_real_probe_runs_in_subprocess_without_injection():
    # 真实系统只在独立进程里查(probe 会置位该进程的 DPI 感知,不影响测试进程);
    # 开不开炉石都合法:0 找到 / 3 未找到
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")   # 子进程输出钉死 utf-8
    result = subprocess.run(
        [sys.executable, "-m", "hsbot.executor", "probe"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, cwd=repo, env=env,
    )
    assert result.returncode in (0, 3), result.stderr
    assert "虚拟屏幕" in result.stdout
