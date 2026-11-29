"""输入后端 —— 安全闸所在。

设计:docs/superpowers/specs/2026-11-27-autoplay-executor-design.md §5 / §6。
- NullBackend:只记录、不注入、不真睡;测试 / 回放 / 干跑唯一允许的后端。
- SendInputBackend:真实注入。构造后恒为未开启;arm(hwnd) 之前任何原语都抛 NotSafeToAct。
  arm(hwnd) 把安全闸绑定到游戏窗口,之后每个受约束的原语前逐项检查:
  前台窗口就是它 → 急停键未按下 → 目标点此刻在它的客户区内、且在屏幕上(每次现读,不靠缓存)。
  前台判定由本层自己做,不依赖调用方。arm() 只要抛错,后端就一定处于未开启状态。
- 没有带安全闸的"松开":松开自己按下的键是无条件的,只有 release_now 一种。
- 线程约定:受约束的原语(move_to / button_down)必须串行调用;其他线程只应调用
  release_now() / disarm()。Mouse 用一把非重入锁把这条约定变成报错。
"""
from __future__ import annotations

import logging
import time
from typing import Protocol

from .coords import Rect, to_normalized
from .win import (
    MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MOVE,
    MOUSEEVENTF_VIRTUALDESK, VK_F12, ExecutorUnavailable, WinApi,
)

log = logging.getLogger(__name__)

PANIC_VK = VK_F12          # 急停键默认值(依据见 spec §7;炉石是否占用待实测,可配置)

MOVE_ABS = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK

RELEASE_ATTEMPTS = 3       # 松开被系统拒绝时的尝试次数。SendInput 返回 0 表示事件被别的线程
                           # 阻塞(MSDN);若原因是前台窗口权限更高,重试也不会成功,所以次数很少,
                           # 仍失败就如实报告。次数与间隔为经验值
RELEASE_RETRY_S = 0.01
SENT_LOG_MAX = 1024        # sent 留档上限:只用于诊断最近一段动作,防止长局里无限增长(经验值)


class NotSafeToAct(RuntimeError):
    """安全闸未通过:该原语没有发送。"""


class PanicStop(NotSafeToAct):
    """急停键按下。"""


class InjectionRejected(NotSafeToAct):
    """系统拒绝了一条输入事件(SendInput 返回 0)。"""


class InputBackend(Protocol):
    # 没有带安全闸的"松开":松开自己按下的键是无条件的,只有 release_now 一种。
    def position(self) -> tuple[int, int] | None: ...
    def bounds(self) -> Rect | None: ...
    def move_to(self, x: int, y: int) -> None: ...
    def button_down(self) -> None: ...
    def release_now(self) -> bool: ...
    def sleep(self, seconds: float) -> None: ...


class NullBackend:
    """只记录、不注入、不真睡。calls = [("move", x, y) | ("down",) | ("up",)]。

    光标与按键状态单独记账,不从 calls 反推:calls 是给人看的日志,可以随时清空;
    而真实后端的光标位置来自系统,不会因为清日志而"忘记"——两者必须一致。
    bounds 是"允许落点的范围",start 是初始光标位置,默认都未知(None)。"""

    def __init__(self, bounds: Rect | None = None,
                 start: tuple[int, int] | None = None) -> None:
        self.calls: list[tuple] = []
        self._pos = start
        self._down = False
        self._bounds = bounds

    def position(self) -> tuple[int, int] | None:
        return self._pos

    def bounds(self) -> Rect | None:
        return self._bounds

    def move_to(self, x: int, y: int) -> None:
        self._pos = (int(x), int(y))
        self.calls.append(("move", int(x), int(y)))

    def button_down(self) -> None:
        self._down = True
        self.calls.append(("down",))

    def release_now(self) -> bool:
        if self._down:
            self._down = False
            self.calls.append(("up",))
        return True

    def sleep(self, seconds: float) -> None:
        pass                      # 不真睡:测试零等待


class SendInputBackend:
    """真实注入(ctypes SendInput)。"""

    def __init__(self, api: WinApi, *, panic_vk: int = PANIC_VK) -> None:
        if not 0 < panic_vk <= 0xFF:
            raise ValueError("急停键的虚拟键码必须在 1..255(0 会静默关掉急停)")
        self.api = api
        self.panic_vk = panic_vk
        self.sent: list[tuple[int, int, int]] = []      # 实际发出的 (nx, ny, flags),留档 / 诊断
        self._armed = False
        self._hwnd: int | None = None                    # 安全闸绑定的游戏窗口
        self._left_down = False                          # 本后端是否按下过左键且尚未松开

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def hwnd(self) -> int | None:
        return self._hwnd

    @property
    def left_down(self) -> bool:
        """本后端是否仍有"按下后没松开"的左键(诊断用;为真时上层应重试 release_now)。"""
        return self._left_down

    def arm(self, hwnd: int) -> None:
        """开启真实注入,并把安全闸绑定到游戏窗口 hwnd。

        只要抛错(参数不合法、窗口不可用、急停键被按住……),后端就一定处于未开启状态:
        不保留之前的绑定,调用方可以放心假设"没抛错 == 已开启"。"""
        try:
            self._confirm_armable(hwnd)
        except BaseException:
            self.disarm()
            raise
        self._hwnd = hwnd
        self._armed = True

    def _confirm_armable(self, hwnd: int) -> None:
        """开启前依次确认,任何一步不满足都抛异常:
        ① 句柄合法;② 进程已是 DPI 感知 —— 本机 Python 默认不感知,那时屏幕与坐标被缩放到
        2048×1152(2026-11-27 实测),按物理像素标定的落点必然错位;
        ③ 多显示器时必须是每显示器级感知(只有系统级感知时,混合 DPI 的屏幕会错位);
        ④ 游戏窗口此刻可用(没最小化、没关闭)—— 客户区矩形在 DPI 置位**之后**才读;
        ⑤ 急停键没有被按住。"""
        if not isinstance(hwnd, int) or isinstance(hwnd, bool) or hwnd <= 0:
            raise ValueError("游戏窗口句柄必须是正整数")
        self.api.enable_dpi_awareness()
        level = self.api.dpi_awareness()
        if level < 1:
            raise ExecutorUnavailable("进程不是 DPI 感知,坐标会被系统缩放;拒绝开启真实注入")
        if level < 2 and self.api.monitor_count() > 1:
            raise ExecutorUnavailable("多显示器下只有系统级 DPI 感知,坐标可能错位;拒绝开启真实注入")
        if self.api.is_minimized(hwnd):
            raise ExecutorUnavailable("游戏窗口已最小化;拒绝开启真实注入")
        client = self.api.client_rect(hwnd)
        if client is None or client.width <= 0 or client.height <= 0:
            raise ExecutorUnavailable("游戏窗口不可用(已关闭);拒绝开启真实注入")
        if self.api.key_pressed(self.panic_vk):
            raise PanicStop("急停键正被按住;不开启真实注入")

    def disarm(self) -> None:
        """关闭真实注入并解除窗口绑定;关之前先松开自己按下的键,松不开就留一条警告。"""
        if not self.release_now():
            log.warning("disarm(): 松开左键失败,后端仍认为左键处于按下状态")
        self._armed = False
        self._hwnd = None

    # ---- InputBackend ----
    def position(self) -> tuple[int, int] | None:
        return self.api.cursor_pos()

    def bounds(self) -> Rect | None:
        """允许落点的范围 = 游戏客户区(每次现读);未开启为 None。"""
        return self.api.client_rect(self._hwnd) if self._armed else None

    def move_to(self, x: int, y: int) -> None:
        vscreen = self.api.virtual_screen()
        self._gate(x, y, vscreen)
        nx, ny = to_normalized(x, y, vscreen)
        self._send(nx, ny, MOVE_ABS)

    def button_down(self) -> None:
        self._gate()
        self._left_down = True           # 先记账再发送:事件送达后若被打断,之后的 release_now 仍会松开
        try:
            self._send(0, 0, MOUSEEVENTF_LEFTDOWN)
        except InjectionRejected:
            self._left_down = False      # 系统明确拒绝:没有按下去
            raise

    def release_now(self) -> bool:
        """只松不按:本后端按下过左键且尚未松开时,绕过安全闸发送"松开";否则不发。

        返回是否已不处于按下状态。被系统拒绝时隔 RELEASE_RETRY_S 重试,共 RELEASE_ATTEMPTS 次;
        仍失败则保持按下状态并返回 False,留给下一次调用。"""
        if not self._left_down:
            return True
        for attempt in range(RELEASE_ATTEMPTS):
            if self.api.send_mouse(0, 0, MOUSEEVENTF_LEFTUP):
                self._note_sent(0, 0, MOUSEEVENTF_LEFTUP)
                self._left_down = False
                return True
            if attempt + 1 < RELEASE_ATTEMPTS:
                time.sleep(RELEASE_RETRY_S)
        return False

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)

    # ---- 安全闸 ----
    def _gate(self, x: int | None = None, y: int | None = None,
              vscreen: Rect | None = None) -> None:
        if not self._armed:
            raise NotSafeToAct("真实注入未开启")
        if self.api.foreground() != self._hwnd:
            raise NotSafeToAct("前台不是游戏窗口")
        if self.api.key_pressed(self.panic_vk):
            raise PanicStop("急停键按下")
        if x is not None:
            # 每次现读窗口矩形,不用开启时的缓存:窗口被移动、缩放、关闭后判断立即跟着变,
            # 否则缓存矩形里的落点可能落到游戏窗口外面、点到别的东西上
            client = self.api.client_rect(self._hwnd)
            if client is None:
                raise NotSafeToAct("游戏窗口已不存在")
            if not client.contains(x, y):
                raise NotSafeToAct(f"目标点({x},{y})不在游戏窗口内")
            if not vscreen.contains(x, y):       # 窗口有一部分在屏幕外时,窗口内的点未必在屏幕上
                raise NotSafeToAct(f"目标点({x},{y})不在屏幕内")

    def _send(self, nx: int, ny: int, flags: int) -> None:
        if not self.api.send_mouse(nx, ny, flags):
            raise InjectionRejected(f"系统拒绝了输入事件(flags=0x{flags:04X})")
        self._note_sent(nx, ny, flags)

    def _note_sent(self, nx: int, ny: int, flags: int) -> None:
        self.sent.append((nx, ny, flags))
        if len(self.sent) > SENT_LOG_MAX:
            del self.sent[:-SENT_LOG_MAX]
