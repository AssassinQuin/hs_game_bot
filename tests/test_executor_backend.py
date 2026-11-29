"""backend:安全闸(spec 2026-11-27-autoplay-executor §5 / §6)。全部用 FakeApi,零注入。"""
import logging

import pytest

from hsbot.executor.backend import (
    RELEASE_ATTEMPTS, SENT_LOG_MAX, InjectionRejected, NotSafeToAct, PanicStop, SendInputBackend,
)
from hsbot.executor.coords import Rect
from hsbot.executor.win import (
    MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MOVE,
    MOUSEEVENTF_VIRTUALDESK, ExecutorUnavailable,
)

MOVE_ABS = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
GAME = 99                      # 游戏窗口的 HWND


class FakeApi:
    """WinApi 的测试替身:只记录,不碰系统。reject = 被"系统拒绝"的事件标志集合。"""

    def __init__(self, vscreen=Rect(0, 0, 2560, 1440), client=Rect(0, 0, 2560, 1440),
                 dpi_after_enable=2, send_ok=True, reject=frozenset(), monitors=1,
                 minimized=False):
        self.vscreen = vscreen
        self.client = client          # 游戏窗口客户区;None = 窗口已不存在
        self.dpi_after_enable = dpi_after_enable
        self.send_ok = send_ok
        self.reject = set(reject)
        self.monitors = monitors
        self.minimized = minimized
        self.fg = GAME                # 前台窗口
        self.sent = []                # 尝试"发出"的 (nx, ny, flags),含被拒绝的
        self.calls = []               # 调用过的 WinApi 方法名
        self.keys_down = set()
        self.dpi = 0

    def enable_dpi_awareness(self):
        self.calls.append("enable_dpi")
        self.dpi = self.dpi_after_enable
        return self.dpi_after_enable != 0

    def dpi_awareness(self):
        return self.dpi

    def monitor_count(self):
        return self.monitors

    def virtual_screen(self):
        return self.vscreen

    def client_rect(self, hwnd):
        return self.client if hwnd == GAME else None

    def is_minimized(self, hwnd):
        return self.minimized and hwnd == GAME

    def foreground(self):
        return self.fg

    def cursor_pos(self):
        return 10, 10

    def key_pressed(self, vk):
        return vk in self.keys_down

    def send_mouse(self, nx, ny, flags):
        self.calls.append("send")
        self.sent.append((nx, ny, flags))
        return self.send_ok and flags not in self.reject


def armed(api, hwnd=GAME):
    backend = SendInputBackend(api)
    backend.arm(hwnd)
    return backend


# ---------- 开启 / 关闭 ----------
def test_fresh_backend_is_disarmed_and_refuses_everything():
    api = FakeApi()
    backend = SendInputBackend(api)
    assert backend.armed is False
    assert backend.bounds() is None
    with pytest.raises(NotSafeToAct):
        backend.move_to(100, 100)
    with pytest.raises(NotSafeToAct):
        backend.button_down()
    assert api.sent == []


def test_arm_enables_dpi_awareness_and_binds_game_window():
    api = FakeApi()
    backend = armed(api)
    assert "enable_dpi" in api.calls
    assert backend.armed is True
    assert backend.hwnd == GAME
    assert backend.bounds() == api.client            # 允许落点的范围 = 游戏客户区
    backend.move_to(2559, 1439)
    assert api.sent == [(65535, 65535, MOVE_ABS)]


def test_arm_refuses_when_process_stays_dpi_unaware():
    backend = SendInputBackend(FakeApi(dpi_after_enable=0))
    with pytest.raises(ExecutorUnavailable):
        backend.arm(GAME)
    assert backend.armed is False


def test_arm_refuses_system_aware_process_on_multi_monitor():
    # 只有系统级 DPI 感知时,混合 DPI 的多屏会错位;单屏不受影响
    backend = SendInputBackend(FakeApi(dpi_after_enable=1, monitors=2))
    with pytest.raises(ExecutorUnavailable):
        backend.arm(GAME)
    assert armed(FakeApi(dpi_after_enable=1, monitors=1)).armed is True


def test_arm_refuses_when_game_window_is_gone_or_minimized():
    backend = SendInputBackend(FakeApi(client=None))
    with pytest.raises(ExecutorUnavailable):
        backend.arm(GAME)
    backend = SendInputBackend(FakeApi(client=Rect(-32000, -32000, 0, 0)))
    with pytest.raises(ExecutorUnavailable):
        backend.arm(GAME)
    assert backend.armed is False


def test_arm_refuses_while_panic_key_is_held():
    api = FakeApi()
    api.keys_down.add(0x7B)
    backend = SendInputBackend(api)
    with pytest.raises(PanicStop):
        backend.arm(GAME)
    assert backend.armed is False


def test_invalid_panic_key_is_rejected():
    with pytest.raises(ValueError):
        SendInputBackend(FakeApi(), panic_vk=0)      # 0 会静默关掉急停


def test_arm_refuses_minimized_window():
    # 最小化窗口的矩形可能在屏幕外很远的地方,且面积不为零:不能只靠"矩形是否为空"判断
    backend = SendInputBackend(
        FakeApi(minimized=True, client=Rect(-32000, -32000, 2560, 1440)))
    with pytest.raises(ExecutorUnavailable, match="最小化"):
        backend.arm(GAME)


def test_arm_rejects_invalid_window_handles_without_side_effects():
    for bad in (True, 0, -1, "99", None, 99.0):
        api = FakeApi()
        backend = SendInputBackend(api)
        with pytest.raises(ValueError):
            backend.arm(bad)
        assert backend.armed is False
        assert "enable_dpi" not in api.calls          # 参数不合法:不碰系统


def test_failed_rearm_leaves_backend_disarmed():
    backend = armed(FakeApi())                        # 已开启
    with pytest.raises(ExecutorUnavailable):
        backend.arm(12345)                            # 换绑到一个不存在的窗口
    assert backend.armed is False                     # arm() 抛错之后恒为未开启,不保留旧绑定
    assert backend.hwnd is None


def test_disarm_closes_gate_and_forgets_window():
    backend = armed(FakeApi())
    backend.disarm()
    assert backend.armed is False
    assert backend.bounds() is None
    with pytest.raises(NotSafeToAct):
        backend.move_to(1, 1)


# ---------- 安全闸 ----------
def test_foreground_other_than_game_window_refuses():
    api = FakeApi()
    backend = armed(api)
    api.fg = 5                                      # 别的窗口到了前台
    with pytest.raises(NotSafeToAct, match="前台"):
        backend.move_to(100, 100)
    assert api.sent == []


def test_panic_key_stops_before_sending():
    api = FakeApi()
    backend = armed(api)
    api.keys_down.add(0x7B)
    with pytest.raises(PanicStop):
        backend.move_to(100, 100)
    assert api.sent == []


def test_target_outside_game_window_refuses():
    # 落点必须在游戏客户区内,不是"在虚拟屏幕内"就行(多屏时别的屏幕也算虚拟屏幕)
    api = FakeApi(client=Rect(0, 0, 1920, 1080))
    backend = armed(api)
    with pytest.raises(NotSafeToAct, match="游戏窗口"):
        backend.move_to(2000, 10)
    assert api.sent == []


def test_target_outside_screen_is_refused_even_inside_window():
    # 窗口有一部分在屏幕外:窗口内的点未必在屏幕上,两个界都要守
    api = FakeApi(client=Rect(-200, 0, 2760, 1440))
    backend = armed(api)
    with pytest.raises(NotSafeToAct, match="屏幕"):
        backend.move_to(-100, 500)
    assert api.sent == []


def test_bounds_is_read_from_the_window_each_time():
    api = FakeApi()
    backend = armed(api)
    api.client = Rect(10, 20, 800, 600)                # 窗口被移动 / 缩放了
    assert backend.bounds() == Rect(10, 20, 800, 600)


def test_gate_uses_the_window_position_right_now_not_a_cached_one():
    # 开启后游戏窗口被缩小 / 移走 / 关闭:落点判断必须跟着变,不能按开启时缓存的矩形放行
    api = FakeApi()
    backend = armed(api)
    api.client = Rect(0, 0, 1920, 1080)             # 窗口缩小了
    with pytest.raises(NotSafeToAct, match="游戏窗口"):
        backend.move_to(2000, 10)
    api.client = None                                # 窗口被关闭了
    with pytest.raises(NotSafeToAct, match="不存在"):
        backend.move_to(10, 10)
    assert api.sent == []


def test_gate_is_rechecked_before_every_primitive():
    api = FakeApi()
    foregrounds = iter((GAME, GAME, 5))             # 第三次检查时已失焦
    api.foreground = lambda: next(foregrounds)
    backend = armed(api)
    backend.move_to(100, 100)
    backend.button_down()
    with pytest.raises(NotSafeToAct):
        backend.move_to(200, 200)
    assert len(api.sent) == 2                       # 第三个原语没有发出


# ---------- 松开 ----------
def test_release_now_only_releases_a_button_this_backend_pressed():
    api = FakeApi()
    backend = SendInputBackend(api)
    backend.release_now()
    assert api.sent == []                           # 没开、没按过:什么都不发
    backend.arm(GAME)
    backend.release_now()
    assert api.sent == []                           # 开了但没按过:什么都不发
    backend.button_down()
    api.fg = 5                                      # 之后安全闸一律不放行
    assert backend.release_now() is True            # 仍然只负责松开
    assert backend.release_now() is True
    assert api.sent == [(0, 0, MOUSEEVENTF_LEFTDOWN), (0, 0, MOUSEEVENTF_LEFTUP)]


def test_failed_send_raises_and_leaves_no_pressed_state():
    api = FakeApi(send_ok=False)
    backend = armed(api)
    with pytest.raises(NotSafeToAct):
        backend.button_down()
    backend.release_now()
    assert api.sent == [(0, 0, MOUSEEVENTF_LEFTDOWN)]   # 只尝试过按下:系统没收下,不存在"待松开"
    assert backend.sent == []                           # 被系统拒绝的事件不算"已发出"


def test_rejected_send_is_reported_as_injection_rejected():
    backend = armed(FakeApi(reject={MOUSEEVENTF_LEFTDOWN}))
    with pytest.raises(InjectionRejected):
        backend.button_down()
    assert backend.left_down is False


def test_release_now_retries_then_reports_failure():
    api = FakeApi(reject={MOUSEEVENTF_LEFTUP})
    backend = armed(api)
    backend.button_down()
    assert backend.left_down is True
    assert backend.release_now() is False           # 松开被系统拒绝
    assert backend.left_down is True                # 仍按着:留给下一次重试
    assert api.sent.count((0, 0, MOUSEEVENTF_LEFTUP)) == RELEASE_ATTEMPTS


def test_release_now_succeeds_on_retry():
    api = FakeApi(reject={MOUSEEVENTF_LEFTUP})
    backend = armed(api)
    backend.button_down()
    real_send, tries = api.send_mouse, []

    def flaky(nx, ny, flags):
        tries.append(flags)
        ok = real_send(nx, ny, flags)
        api.reject.clear()                          # 这一次之后系统放行
        return ok

    api.send_mouse = flaky
    assert backend.release_now() is True
    assert backend.left_down is False
    assert tries.count(MOUSEEVENTF_LEFTUP) == 2


def test_disarm_releases_pressed_button():
    api = FakeApi()
    backend = armed(api)
    backend.button_down()
    backend.disarm()
    assert api.sent[-1] == (0, 0, MOUSEEVENTF_LEFTUP)
    assert backend.left_down is False
    assert backend.armed is False


def test_disarm_warns_when_button_cannot_be_released(caplog):
    api = FakeApi(reject={MOUSEEVENTF_LEFTUP})
    backend = armed(api)
    backend.button_down()
    with caplog.at_level(logging.WARNING):
        backend.disarm()
    assert "松开左键失败" in caplog.text              # 松不开不能悄无声息
    assert backend.armed is False


def test_pressed_state_is_recorded_before_the_press_is_sent():
    # 按下事件送达后立刻被打断(如 Ctrl+C):后端必须仍记得"按下了",之后才会去松开
    api = FakeApi()
    backend = armed(api)
    real_send = api.send_mouse

    def interrupted(nx, ny, flags):
        real_send(nx, ny, flags)
        raise KeyboardInterrupt                       # 事件已送达,然后被打断

    api.send_mouse = interrupted
    with pytest.raises(KeyboardInterrupt):
        backend.button_down()
    assert backend.left_down is True
    api.send_mouse = real_send
    assert backend.release_now() is True
    assert api.sent[-1] == (0, 0, MOUSEEVENTF_LEFTUP)


def test_sent_log_is_capped():
    api = FakeApi()
    backend = armed(api)
    for x in range(SENT_LOG_MAX + 40):
        backend.move_to(x % 2560, 10)
    assert len(backend.sent) == SENT_LOG_MAX
    assert backend.sent[-1][0] > 0                    # 留下的是最近的一段
