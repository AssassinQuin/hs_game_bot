"""mouse:点击 / 拖拽的调用序列(spec 2026-11-27-autoplay-executor §5)。

只用假后端:NullBackend 系(记录调用),或真实 SendInputBackend 配 FakeApi(安全闸是真的,系统调用是假的)。
"""
import logging
import random
import threading

import pytest

from hsbot.executor.backend import (
    InjectionRejected, NotSafeToAct, NullBackend, PanicStop, SendInputBackend,
)
from hsbot.executor.coords import Rect
from hsbot.executor.mouse import Mouse
from hsbot.executor.win import MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
from tests.test_executor_backend import GAME, FakeApi


class TimedBackend(NullBackend):
    """把等待也记下来,用于断言拟人化时序。"""

    def sleep(self, seconds):
        if seconds > 0:
            self.calls.append(("sleep", round(seconds, 4)))


def make(humanize=False, seed=1, backend=None):
    backend = backend or NullBackend()
    return backend, Mouse(backend, humanize=humanize, rng=random.Random(seed))


def test_first_move_goes_straight_when_position_unknown():
    backend, mouse = make()
    mouse.move_to(10, 10)
    assert backend.calls == [("move", 10, 10)]


def test_move_to_same_spot_emits_nothing():
    backend, mouse = make()
    mouse.move_to(10, 10)
    backend.calls.clear()
    mouse.move_to(10, 10)
    assert backend.calls == []


def test_click_emits_straight_path_then_down_up():
    backend, mouse = make()
    mouse.move_to(10, 10)
    backend.calls.clear()
    mouse.click(100, 200)
    assert backend.calls == [
        ("move", 40, 73), ("move", 70, 137), ("move", 100, 200), ("down",), ("up",),
    ]


def test_drag_picks_up_in_small_steps_then_travels_and_releases():
    backend, mouse = make()
    mouse.move_to(0, 0)
    backend.calls.clear()
    mouse.drag(0, 0, 300, 400)
    assert backend.calls == [
        ("down",),
        ("move", 4, 5), ("move", 8, 11), ("move", 12, 16),       # 拾取:先走 4%
        ("move", 108, 144), ("move", 204, 272), ("move", 300, 400),
        ("up",),
    ]


def test_drag_still_releases_when_backend_fails_midway():
    class Boom(TimedBackend):
        def move_to(self, x, y):
            super().move_to(x, y)
            if (x, y) == (300, 400):
                raise RuntimeError("注入失败")

    backend, mouse = make(backend=Boom())
    mouse.move_to(0, 0)
    with pytest.raises(RuntimeError):
        mouse.drag(0, 0, 300, 400)
    assert backend.calls[-1] == ("up",)
    assert backend.calls.count(("down",)) == 1


# ---------- 按下的键一定会松开 ----------
class GateAlwaysShutBackend(TimedBackend):
    """带一个"必被安全闸拒绝"的松开方法,模拟按住期间失焦 / 急停。
    门面不该调用它:松开自己按下的键必须无条件。"""

    def button_up(self):
        raise NotSafeToAct("前台不是游戏窗口")


def test_click_releases_even_when_gate_would_refuse():
    backend = GateAlwaysShutBackend()
    _, mouse = make(backend=backend)
    mouse.move_to(10, 10)
    backend.calls.clear()
    mouse.click(100, 200)
    assert backend.calls.count(("down",)) == 1
    assert backend.calls.count(("up",)) == 1          # 松开了:不多不少一次
    assert backend.calls[-1] == ("up",)


class NeverReleaseBackend(NullBackend):
    """松开始终失败:后端一直认为左键处于按下状态。"""

    def release_now(self):
        return False


def test_click_raises_when_button_cannot_be_released():
    backend = NeverReleaseBackend()
    _, mouse = make(backend=backend)
    mouse.move_to(10, 10)
    with pytest.raises(InjectionRejected, match="松开左键失败"):   # 属于"系统拒绝"一类
        mouse.click(100, 200)


class ReleaseRaisesBackend(NullBackend):
    """松开时后端自身出错(不是返回 False,而是抛异常)。"""

    def release_now(self):
        raise OSError("系统查询失败")


def test_release_error_does_not_mask_the_original_exception(caplog):
    class Boom(ReleaseRaisesBackend):
        def move_to(self, x, y):
            super().move_to(x, y)
            if self._down and (x, y) == (300, 400):
                raise PanicStop("急停键按下")

    backend = Boom()
    _, mouse = make(backend=backend)
    mouse.move_to(0, 0)
    with pytest.raises(PanicStop), caplog.at_level(logging.WARNING):
        mouse.drag(0, 0, 300, 400)
    assert "松开左键" in caplog.text                 # 松开出错必须可见


class BlockingPressBackend(NullBackend):
    """按下后卡住,直到被告知可以继续 —— 用来制造"上一个动作还没结束"。"""

    def __init__(self):
        super().__init__()
        self.pressed = threading.Event()
        self.go = threading.Event()

    def button_down(self):
        super().button_down()
        self.pressed.set()
        self.go.wait(timeout=5)


def test_mouse_refuses_a_second_action_while_one_is_running():
    backend = BlockingPressBackend()
    _, mouse = make(backend=backend)
    mouse.move_to(10, 10)
    errors = []

    def first_action():
        try:
            mouse.drag(0, 0, 300, 400)
        except BaseException as exc:  # noqa: BLE001  线程里的任何异常都要带回主线程
            errors.append(exc)

    worker = threading.Thread(target=first_action)
    worker.start()
    assert backend.pressed.wait(timeout=5)
    with pytest.raises(RuntimeError, match="并发"):
        mouse.click(500, 500)                        # 上一个动作还没结束:拒绝,而不是交错执行
    backend.go.set()
    worker.join(timeout=5)
    assert errors == []
    assert backend.calls.count(("down",)) == 1
    assert backend.calls.count(("up",)) == 1


def test_drag_keeps_original_exception_when_release_fails(caplog):
    class Boom(NeverReleaseBackend):
        def move_to(self, x, y):
            super().move_to(x, y)
            if self._down and (x, y) == (300, 400):
                raise PanicStop("急停键按下")

    backend = Boom()
    _, mouse = make(backend=backend)
    mouse.move_to(0, 0)
    with pytest.raises(PanicStop), caplog.at_level(logging.WARNING):
        mouse.drag(0, 0, 300, 400)
    assert "松开左键失败" in caplog.text              # 松开失败必须可见
    assert backend.calls.count(("down",)) == 1
    assert ("up",) not in backend.calls


class FocusLeavesAfterPress(FakeApi):
    """左键刚按下,前台就变成了别的窗口(模拟按住期间失焦)。真实安全闸 + 假系统调用。"""

    def send_mouse(self, nx, ny, flags):
        ok = super().send_mouse(nx, ny, flags)
        if flags == MOUSEEVENTF_LEFTDOWN:
            self.fg = 5
        return ok


def test_click_releases_when_focus_leaves_during_hold():
    api = FocusLeavesAfterPress()
    backend = SendInputBackend(api)
    backend.arm(GAME)
    mouse = Mouse(backend, humanize=False)
    mouse.click(600, 400)                            # 这一下已经完成:不报错
    flags = [f for _, _, f in api.sent]
    assert flags.count(MOUSEEVENTF_LEFTDOWN) == 1
    assert flags.count(MOUSEEVENTF_LEFTUP) == 1      # 失焦也松开了
    assert backend.left_down is False
    with pytest.raises(NotSafeToAct):                # 下一个动作才会被安全闸拦下
        mouse.click(700, 400)


def test_drag_stops_and_releases_when_focus_leaves_midway():
    api = FocusLeavesAfterPress()
    backend = SendInputBackend(api)
    backend.arm(GAME)
    mouse = Mouse(backend, humanize=False)
    with pytest.raises(NotSafeToAct):
        mouse.drag(0, 0, 300, 400)
    flags = [f for _, _, f in api.sent]
    assert flags.count(MOUSEEVENTF_LEFTDOWN) == 1
    assert flags.count(MOUSEEVENTF_LEFTUP) == 1      # 停下了,而且松开了
    assert backend.left_down is False


class PositionLostWhilePressed(NullBackend):
    """按住期间后端报不出光标位置(模拟系统查询失败)。"""

    def position(self):
        return None if self._down else super().position()


def test_drag_still_finishes_when_position_becomes_unknown():
    backend = PositionLostWhilePressed()
    _, mouse = make(backend=backend)
    mouse.move_to(0, 0)
    backend.calls.clear()
    mouse.drag(0, 0, 300, 400)
    assert backend.calls == [
        ("down",),
        ("move", 4, 5), ("move", 8, 11), ("move", 12, 16),
        ("move", 300, 400),                           # 不知起点:余下路径直达
        ("up",),
    ]


# ---------- 轨迹不越出允许范围 ----------
def test_arc_flips_to_the_side_that_fits_bounds():
    # 起终点贴着窗口下沿:向下鼓会越出窗口,应自动改成向上鼓
    bounds = Rect(0, 0, 200, 60)
    for seed in range(20):
        backend = NullBackend(bounds=bounds)
        _, mouse = make(humanize=True, seed=seed, backend=backend)
        mouse.move_to(10, 50)
        backend.calls.clear()
        mouse.move_to(190, 50)
        moves = [(c[1], c[2]) for c in backend.calls if c[0] == "move"]
        assert moves[-1] == (190, 50)
        assert all(bounds.contains(*p) for p in moves), f"seed {seed} 的轨迹越界"
        assert len(moves) > 3                         # 仍然走弧线,没有退化成直线


def test_arc_falls_back_to_straight_line_when_no_side_fits():
    bounds = Rect(0, 0, 200, 30)                      # 很窄:大弧两侧都放不下
    steps_by_seed = {}
    for seed in range(20):
        backend = NullBackend(bounds=bounds)
        _, mouse = make(humanize=True, seed=seed, backend=backend)
        mouse.move_to(10, 15)
        backend.calls.clear()
        mouse.move_to(190, 15)
        moves = [(c[1], c[2]) for c in backend.calls if c[0] == "move"]
        assert moves[-1] == (190, 15)
        assert all(bounds.contains(*p) for p in moves), f"seed {seed} 的轨迹越界"
        steps_by_seed[seed] = len(moves)
    assert 3 in steps_by_seed.values()                # 有的种子两侧都放不下:退成直线(3 步)
    assert any(n > 3 for n in steps_by_seed.values())  # 放得下的仍是弧线


def test_motion_starting_outside_bounds_goes_straight_to_target():
    # 光标此刻在允许范围之外(标题栏、别的屏幕):轨迹的起点无从谈起,直达目标。
    # 否则轨迹的头几个点都在范围外,每次移动都会被安全闸拒绝,而且永远不会自行恢复。
    backend = NullBackend(bounds=Rect(0, 0, 800, 600), start=(100, -15))
    _, mouse = make(humanize=True, backend=backend)
    mouse.click(100, 5)
    assert backend.calls == [("move", 100, 5), ("down",), ("up",)]


# ---------- 拟人化时序 ----------
def test_humanized_click_holds_between_down_and_up():
    backend = TimedBackend()
    _, mouse = make(humanize=True, backend=backend)
    mouse.move_to(10, 10)
    backend.calls.clear()
    mouse.click(600, 400)
    kinds = [c[0] for c in backend.calls]
    i, j = kinds.index("down"), kinds.index("up")
    assert kinds[i + 1:j] == ["sleep"]
    assert 0.06 <= backend.calls[i + 1][1] <= 0.15          # 按下到松开 60–150ms
    assert kinds[:i].count("move") > 3                       # 弧线轨迹,多于直线 3 步


def test_humanized_drag_sleeps_after_pressing_before_moving():
    backend = TimedBackend()
    _, mouse = make(humanize=True, backend=backend)
    mouse.move_to(0, 0)
    backend.calls.clear()
    mouse.drag(0, 0, 300, 400)
    i = [c[0] for c in backend.calls].index("down")
    assert backend.calls[i + 1] == ("sleep", 0.12)           # 拾取停顿
    assert backend.calls[-1] == ("up",)
